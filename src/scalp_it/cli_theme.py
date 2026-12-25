"""`scalp-theme-snapshot` — 키움 테마 목록·구성종목을 오늘 날짜 스냅샷으로 저장한다.

키움 테마 API(``ka90001`` / ``ka90002``)는 현재 소속만 준다. 짝꿍매매 검증에
필요한 "그날 같은 테마였나" 는 **매일 저장해야만** 룩어헤드 없이 복원된다. 그래서
이 명령은 매일 장 마감 후 한 번 돌리는 용도다.

테마 목록은 100행 페이지 두 번이면 끝나고, 구성종목은 테마당 한 콜이다.
2026-08-23 실측은 테마 142개 · 테마-종목 903행 · 약 145콜 · sleep 0.3s 로 54초였다
(``qry_tp`` · ``date_tp`` · ``flu_pl_amt_tp`` · ``stex_tp`` 를 바꿔도 142개로 같았다).
분봉 수집기와 같은 API 키를 쓰므로 sleep 을 0.3 아래로 내리지 않는다.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from .adapters.kiwoom import KiwoomClient, KiwoomError, api_credentials
from .theme.store import (
    connect,
    count_groups,
    count_members,
    init_theme_tables,
    normalize_snapshot_date,
    upsert_theme_groups,
    upsert_theme_members,
)

#: 스냅샷 날짜는 한국 거래일 기준이다. 서버 tz 가 무엇이든 KST 로 찍는다.
_KST = ZoneInfo("Asia/Seoul")

#: 재시도 뒤에도 못 받은 테마가 이 비율을 넘으면 저장하지 않는다. 한두 테마가 빠진 오늘 것은
#: 어제 것보다 낫지만, 크게 잘린 것은 온전한 어제 것보다 나쁘다. 근거 있는 값은 아니고 안전선이다.
MAX_FAILED_SHARE = 0.05


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="키움 테마 그룹·구성종목 일일 스냅샷 (ka90001/ka90002)")
    parser.add_argument("--dsn", default=None, help="생략 시 KR_QUANT_DB")
    parser.add_argument("--date", default=None,
                        help="스냅샷 날짜 YYYYMMDD 또는 YYYY-MM-DD. 기본 오늘")
    parser.add_argument("--sleep", type=float, default=0.3,
                        help="콜 사이 대기(초). 분봉 수집기와 키를 공유하므로 0.3 이상")
    parser.add_argument("--stex-tp", default="1", help="거래소 구분. 1=KRX")
    parser.add_argument("--limit", type=int, default=None,
                        help="앞에서부터 N개 테마만 (점검용)")
    parser.add_argument("--dry-run", action="store_true",
                        help="테마 목록만 받아 출력하고 구성종목 호출·DB 쓰기를 하지 않는다")
    return parser


def _fetch_members(kiwoom: KiwoomClient, groups: list[dict], *,
                   stex_tp: str) -> tuple[dict[str, list[dict]], list[str]]:
    """테마별 구성종목 → ``(테마코드별 행, 실패한 테마코드)``.

    전송 오류(``httpx.HTTPError``)도 그 테마만의 실패다. 어댑터는 API 오류만 ``KiwoomError`` 로
    바꾸므로, 안 잡으면 502 하나가 남은 테마 전부를 날린다(cli_intraday 와 같은 처리).
    """
    got: dict[str, list[dict]] = {}
    failed: list[str] = []
    for i, g in enumerate(groups, 1):
        code = g["theme_code"]
        try:
            got[code] = kiwoom.theme_members(code, stex_tp=stex_tp)
        except (KiwoomError, httpx.HTTPError) as exc:
            failed.append(code)
            print(f"  [{i}/{len(groups)}] {code} {g['theme_name']}: 실패 — {exc}", file=sys.stderr)
            continue
        if i % 25 == 0 or i == len(groups):
            print(f"  [{i}/{len(groups)}] 누적 종목 {sum(map(len, got.values())):,}행",
                  file=sys.stderr)
    return got, failed


def main(
    argv: list[str] | None = None,
    *,
    client: httpx.Client | None = None,
    kiwoom_api: Any = None,
) -> int:
    args = build_parser().parse_args(argv)

    try:
        snapshot_date = normalize_snapshot_date(args.date or datetime.now(tz=_KST).date())
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    try:
        appkey, secret = api_credentials()
    except KiwoomError as exc:
        print(f"\n{exc}\n", file=sys.stderr)
        return 1
    kiwoom = KiwoomClient(appkey, secret, client=client, sleep=args.sleep, kiwoom_api=kiwoom_api)

    started = time.monotonic()
    try:
        groups = kiwoom.theme_groups(stex_tp=args.stex_tp)
    except KiwoomError as exc:
        print(f"테마 목록 실패: {exc}", file=sys.stderr)
        return 1
    if args.limit:
        groups = groups[: max(0, int(args.limit))]
    print(f"스냅샷 {snapshot_date} · 테마 {len(groups)}개 · sleep {args.sleep}s", file=sys.stderr)

    if args.dry_run:
        for g in groups:
            print(f"  {g['theme_code']} {g['theme_name']} ({g['stk_num']}종목)", file=sys.stderr)
        print(len(groups))
        return 0

    if not groups:
        print("테마가 하나도 없다. 저장하지 않는다.", file=sys.stderr)
        return 1

    try:
        conn = connect(args.dsn)
    except Exception as exc:  # noqa: BLE001 — DSN 미설정·드라이버별 접속 오류를 한데 잡는다
        print(f"DB 접속 실패: {exc}", file=sys.stderr)
        return 1

    try:
        # 다 받은 뒤에 쓴다. 감지기는 가장 최근 snapshot_date 를 통째로 쓰므로, 받으면서 쓰다
        # 중간에 죽으면 잘린 스냅샷이 다음 장의 테마 전부가 된다.
        members, failed = _fetch_members(kiwoom, groups, stex_tp=args.stex_tp)
        if failed:
            retry = [g for g in groups if g["theme_code"] in failed]
            print(f"실패 {len(retry)}테마 재시도", file=sys.stderr)
            again, failed = _fetch_members(kiwoom, retry, stex_tp=args.stex_tp)
            members.update(again)
        if len(failed) > len(groups) * MAX_FAILED_SHARE:
            print(f"테마 {len(groups)}개 중 {len(failed)}개를 못 받았다 — 저장하지 않는다"
                  "(직전 스냅샷이 최신으로 남는다).", file=sys.stderr)
            return 1

        init_theme_tables(conn)
        upsert_theme_groups(conn, snapshot_date, groups)
        total_members = sum(upsert_theme_members(conn, snapshot_date, m)
                            for m in members.values())

        elapsed = time.monotonic() - started
        print(
            f"\n{snapshot_date} 테마 {count_groups(conn, snapshot_date):,}개 · "
            f"테마-종목 {count_members(conn, snapshot_date):,}행 적재 "
            f"(전체 테마 {count_groups(conn):,} · 종목 {count_members(conn):,}) · "
            f"{elapsed:.0f}s",
            file=sys.stderr,
        )
        if failed:
            print(f"실패 {len(failed)}테마: {','.join(failed)}", file=sys.stderr)
        print(total_members)
        return 1 if failed else 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
