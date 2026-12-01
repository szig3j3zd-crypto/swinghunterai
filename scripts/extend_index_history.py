import sys
import time
from datetime import date, timedelta
from pathlib import Path

# python scripts/xxx.py で直接実行した場合、sys.path[0]はscripts/自身になり
# プロジェクトルートが見えないため、絶対importが解決できるよう明示的に追加する
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from database.db import create_connection
from database.stock_price_repository import save_stock_data

from data.download_manager import DownloadManager
from data.csv_writer import save_stock_csv
from data.validator.data_validator import DataValidator

REQUEST_SLEEP = 1
# yfinanceのperiodには"20y"のような任意年数の指定肢が無く、10y/5y/...の次は
# "max"（その銘柄でYahoo Financeが持つ全期間）しか無い。2026-10-18、既存の
# 10年データをさらに過去へ拡張する要望のため"10y"から変更した
DOWNLOAD_PERIOD = "max"

# 2026-10-31、Turso Freeプランの月間Rows Written上限（1,000万行）に達して
# 書き込みが全面ブロックされた（"writes are blocked"）。他の通常利用分の
# 余裕も残すため、このスクリプト単体では上限の50%（500万行）に達した
# 時点で自主的に打ち切り、残りの銘柄は翌月のクォータリセット後に回す
MONTHLY_ROWS_WRITTEN_LIMIT = 10_000_000
RUN_SAFETY_LIMIT = int(MONTHLY_ROWS_WRITTEN_LIMIT * 0.5)

manager = DownloadManager()


def get_short_history_index_stocks():
    """
    日経225 or JPX400 構成銘柄のうち、直近20年に満たない履歴しか
    持っていない銘柄を取得する（2026-10-18、10年→20年に変更。
    DOWNLOAD_PERIODを"max"にしたことに合わせ、既に深い履歴を
    持つ銘柄を再取得対象から除外するための閾値を広げた）
    """

    cutoff = (date.today() - timedelta(days=365 * 20)).isoformat()

    conn = create_connection()

    query = """
    SELECT sm.code, sm.ticker, sm.company_name,
           MIN(sp.date) AS min_date
    FROM stock_master sm
    LEFT JOIN stock_prices sp ON sm.code = sp.code
    WHERE sm.active = 1
      AND (sm.nikkei225 = 1 OR sm.jpx400 = 1)
    GROUP BY sm.code
    HAVING min_date IS NULL OR min_date > ?
    ORDER BY sm.code
    """

    import pandas as pd

    data = pd.read_sql_query(query, conn, params=(cutoff,))

    conn.close()

    return data


def main():

    start_time = time.time()

    print("=" * 40)
    print("日経225/JPX400 データ拡張開始（最大取得可能期間まで）")
    print("=" * 40)

    stocks = get_short_history_index_stocks()

    total = len(stocks)

    print(f"対象 : {total}件")

    success = 0
    error = 0
    rows_written = 0
    stopped_early = False

    for index, (_, stock) in enumerate(stocks.iterrows(), start=1):

        code = stock["code"]
        ticker = stock["ticker"]
        company_name = stock["company_name"]

        print("-" * 40)
        print(f"{code} {company_name} 拡張取得開始")

        try:

            provider_name, stock_data = manager.download(
                ticker=ticker,
                period=DOWNLOAD_PERIOD
            )

            if stock_data is None or stock_data.empty:
                print("取得失敗")
                error += 1
                continue

            if not DataValidator.validate(stock_data):
                print("データ検証失敗")
                error += 1
                continue

            insert_count, duplicate_count = save_stock_data(
                stock_data,
                code
            )

            save_stock_csv(
                stock_data,
                company_name,
                ticker
            )

            print(f"Provider : {provider_name}")
            print(f"取得件数 : {len(stock_data)}")
            print(f"新規保存 : {insert_count}")
            print(f"重複 : {duplicate_count}")

            rows_written += insert_count
            success += 1

        except Exception as e:
            print(e)
            error += 1

        if rows_written >= RUN_SAFETY_LIMIT:
            print("=" * 40)
            print(
                f"書き込み件数が月間上限の50%"
                f"（{RUN_SAFETY_LIMIT:,}行）に達したため、"
                f"安全のためここで打ち切ります"
            )
            print(f"残り {total - index}件は翌月のクォータリセット後に実行してください")
            print("=" * 40)
            stopped_early = True
            break

        time.sleep(REQUEST_SLEEP)

    elapsed = time.time() - start_time

    print("=" * 40)
    print(
        "日経225/JPX400 データ拡張中断（上限到達）"
        if stopped_early
        else "日経225/JPX400 データ拡張完了"
    )
    print("=" * 40)
    print(f"対象 : {total}")
    print(f"成功 : {success}")
    print(f"失敗 : {error}")
    print(f"累計書き込み行数 : {rows_written:,}")
    print(f"処理時間 : {elapsed:.1f}秒")


if __name__ == "__main__":
    main()
