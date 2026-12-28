import json
import os
import time
import xml.etree.ElementTree as ET
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
import requests

DATA_FILE = "data.json"
PEAKS_FILE = "peaks.json"
API_KEY = os.environ.get("DATA_GO_KR_KEY", "").strip()
API_URLS = [
    "http://apis.data.go.kr/1613000/RTMSDataSvcAptTrade/getRTMSDataSvcAptTrade",
    "https://apis.data.go.kr/1613000/RTMSDataSvcAptTrade/getRTMSDataSvcAptTrade",
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "application/xml,text/xml;q=0.9,*/*;q=0.8",
    "Connection": "close",
}

KST = timezone(timedelta(hours=9))
NOW = datetime.now(KST)
TODAY = NOW.strftime("%Y-%m-%d")

# 1. 스캔할 7개 지역구
TARGET_REGIONS = [
    {"lawd_cd": "11230", "gu": "동대문구"},
    {"lawd_cd": "11740", "gu": "강동구"},
    {"lawd_cd": "41131", "gu": "성남시 수정구"},
    {"lawd_cd": "41133", "gu": "성남시 중원구"},
    {"lawd_cd": "41135", "gu": "성남시 분당구"},
    {"lawd_cd": "41465", "gu": "용인시 수지구"},
    {"lawd_cd": "41450", "gu": "하남시"},
]

# 2. 필터 조건
AREA_MIN = 48.0       # 전용 48㎡ 이상
AREA_MAX = 69.0       # 전용 69㎡ 이하 (20평대)
BUILD_YEAR_MIN = 1997 # 1997년 이후 준공
PRICE_MIN = 9.0       # 최근 거래가 9억 이상
PRICE_MAX = 12.0      # 최근 거래가 12억 이하
MIN_TRADES_6M = 2     # 최근 6개월 거래 2건 이상
PEAK_START_YEAR = 2020

# 3. 알고 있는 네이버 단지번호만 선택적으로 등록 (키: "법정동코드_법정동_단지명")
NAVER_COMPLEX_MAP = {
    "41465_죽전동_현암마을동성2차": "8174",
}


def load_peaks():
    if os.path.exists(PEAKS_FILE):
        try:
            with open(PEAKS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def save_peaks(peaks: dict):
    with open(PEAKS_FILE, "w", encoding="utf-8") as f:
        json.dump(peaks, f, ensure_ascii=False, indent=2)


def make_complex_id(lawd_cd: str, umd_nm: str, apt_nm: str) -> str:
    return f"{lawd_cd}_{umd_nm}_{apt_nm}".replace(" ", "")


def build_naver_url(complex_no: str) -> str:
    if not complex_no:
        return ""
    return f"https://fin.land.naver.com/complexes/{complex_no}?tab=article&articleSortingType=PRICE_ASC"


def fetch_trades(lawd_cd: str, deal_ymd: str):
    """특정 지역(lawd_cd)의 해당 월(YYYYMM) 아파트 매매 실거래가 조회"""
    params = {
        "serviceKey": API_KEY,
        "LAWD_CD": lawd_cd,
        "DEAL_YMD": deal_ymd,
        "numOfRows": 1000,
        "pageNo": 1,
    }

    res = None
    last_err = None

    for url in API_URLS:
        for _ in range(2):
            try:
                res = requests.get(url, params=params, headers=HEADERS, timeout=10)
                res.raise_for_status()
                break
            except Exception as e:
                last_err = e
                time.sleep(0.4)
        if res is not None and res.ok:
            break

    if res is None or not res.ok:
        print(f"[건너뜀] {lawd_cd} {deal_ymd} 실패: {last_err}")
        return []

    root = ET.fromstring(res.text)
    result_code = root.findtext(".//resultCode")
    if result_code and result_code not in ("00", "000"):
        msg = root.findtext(".//resultMsg") or "알 수 없는 오류"
        print(f"[API 오류] {lawd_cd} {deal_ymd} ({result_code}): {msg}")
        return []

    trades = []
    for item in root.findall(".//item"):
        apt_nm = (item.findtext("aptNm") or "").strip()
        umd_nm = (item.findtext("umdNm") or "").strip()
        amt_str = (item.findtext("dealAmount") or "").replace(",", "").strip()
        area_str = (item.findtext("excluUseAr") or "0").strip()
        build_str = (item.findtext("buildYear") or "0").strip()
        y = (item.findtext("dealYear") or "").strip()
        m = (item.findtext("dealMonth") or "").strip().zfill(2)
        d = (item.findtext("dealDay") or "").strip().zfill(2)

        if not amt_str.isdigit():
            continue

        try:
            area = float(area_str)
        except ValueError:
            continue

        build_year = int(build_str) if build_str.isdigit() else 0

        trades.append({
            "lawd_cd": lawd_cd,
            "apt_nm": apt_nm,
            "umd_nm": umd_nm,
            "price_eok": round(int(amt_str) / 10000, 2),
            "area": area,
            "build_year": build_year,
            "date": f"{y}-{m}-{d}",
        })
    return trades


def fetch_region_months(lawd_cd: str, months: list[str], label: str = ""):
    all_trades = []
    for i, ym in enumerate(months, 1):
        all_trades.extend(fetch_trades(lawd_cd, ym))
        if label and i % 12 == 0:
            print(f"[{label}] {lawd_cd}: {i}/{len(months)}개월 완료")
    return lawd_cd, all_trades


def get_months_since(start_year: int, start_month: int = 1):
    months = []
    y, m = start_year, start_month
    while (y, m) <= (NOW.year, NOW.month):
        months.append(f"{y}{m:02d}")
        m += 1
        if m > 12:
            m = 1
            y += 1
    return months


def get_recent_months(count=6):
    months = []
    y, m = NOW.year, NOW.month
    for _ in range(count):
        months.append(f"{y}{m:02d}")
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    return months


def collect_data():
    if not API_KEY:
        raise RuntimeError("DATA_GO_KR_KEY 환경변수가 설정되지 않았습니다. GitHub Secrets를 확인하세요.")

    gu_map = {r["lawd_cd"]: r["gu"] for r in TARGET_REGIONS}
    lawd_codes = [r["lawd_cd"] for r in TARGET_REGIONS]
    recent_months = get_recent_months(6)

    # 1) 최근 6개월 병렬 조회
    print(f"[1/3] 7개 지역구 최근 6개월 실거래가 조회 시작...")
    recent_cache = {}
    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = [
            executor.submit(fetch_region_months, code, recent_months)
            for code in lawd_codes
        ]
        for fut in as_completed(futures):
            code, trades = fut.result()
            recent_cache[code] = trades
            print(f"  - {gu_map[code]}({code}): {len(trades)}건 수집")

    # 2) 조건 필터링 (전용 48~69㎡, 1997년 이후, 최근 거래가 9~12억, 최근 6개월 2건 이상)
    grouped = defaultdict(list)
    for code, trades in recent_cache.items():
        for t in trades:
            if not (AREA_MIN <= t["area"] <= AREA_MAX):
                continue
            if t["build_year"] < BUILD_YEAR_MIN:
                continue
            cid = make_complex_id(code, t["umd_nm"], t["apt_nm"])
            grouped[cid].append(t)

    candidates = {}
    for cid, trades in grouped.items():
        if len(trades) < MIN_TRADES_6M:
            continue
        trades.sort(key=lambda x: x["date"], reverse=True)
        latest = trades[0]
        if not (PRICE_MIN <= latest["price_eok"] <= PRICE_MAX):
            continue
        candidates[cid] = trades

    print(f"[2/3] 조건 통과 단지 수: {len(candidates)}개")

    # 3) peaks.json 연동 (미등록 신규 단지가 속한 지역구만 2020년~현재 조회)
    peaks = load_peaks()
    peaks_changed = False

    missing_cids = [cid for cid in candidates if cid not in peaks]
    if missing_cids:
        missing_codes = sorted({candidates[cid][0]["lawd_cd"] for cid in missing_cids})
        print(f"[3/3] 역대 최고가 미등록 {len(missing_cids)}개 단지 -> {len(missing_codes)}개 지역구 과거 조회 시작")
        all_months = get_months_since(PEAK_START_YEAR, 1)

        hist_cache = {}
        with ThreadPoolExecutor(max_workers=4) as executor:
            futures = [
                executor.submit(fetch_region_months, code, all_months, "과거조회")
                for code in missing_codes
            ]
            for fut in as_completed(futures):
                code, trades = fut.result()
                hist_cache[code] = trades
                print(f"  - {gu_map[code]}({code}) 과거 조회 완료: {len(trades)}건")

        # 지역구별·단지별 20평대 최고가 계산
        hist_grouped = defaultdict(list)
        for code, trades in hist_cache.items():
            for t in trades:
                if AREA_MIN <= t["area"] <= AREA_MAX:
                    cid = make_complex_id(code, t["umd_nm"], t["apt_nm"])
                    hist_grouped[cid].append(t)

        for cid in missing_cids:
            h_trades = hist_grouped.get(cid, candidates[cid])
            peak_item = max(h_trades, key=lambda x: x["price_eok"])
            peaks[cid] = {
                "peakPrice": peak_item["price_eok"],
                "peakDate": peak_item["date"],
                "aptName": peak_item["apt_nm"],
            }
            peaks_changed = True
    else:
        print("[3/3] 모든 단지가 peaks.json에 이미 등록되어 있습니다.")

    # 4) 최종 data.json 생성 (하락률 높은순 정렬)
    results = []
    for cid, trades in candidates.items():
        latest = trades[0]
        recent_peak = max(trades, key=lambda x: x["price_eok"])

        saved_peak = peaks.get(cid, {})
        peak_price = saved_peak.get("peakPrice", recent_peak["price_eok"])
        peak_date = saved_peak.get("peakDate", recent_peak["date"])

        if recent_peak["price_eok"] > peak_price:
            peak_price = recent_peak["price_eok"]
            peak_date = recent_peak["date"]
            peaks[cid] = {
                "peakPrice": peak_price,
                "peakDate": peak_date,
                "aptName": recent_peak["apt_nm"],
            }
            peaks_changed = True

        pyeong = round(latest["area"] / 2.48)
        complex_no = NAVER_COMPLEX_MAP.get(cid, "")
        drop_rate = ((latest["price_eok"] - peak_price) / peak_price * 100) if peak_price else 0

        results.append({
            "gu": gu_map[latest["lawd_cd"]],
            "dong": latest["umd_nm"],
            "name": f"{latest['apt_nm']} ({latest['build_year']}년식 · {len(trades)}건)",
            "areaType": "20평대",
            "areaPyeong": pyeong,
            "peakPrice": peak_price,
            "currentPrice": latest["price_eok"],
            "recent3mPrice": latest["price_eok"],
            "complexNo": complex_no,
            "articleNo": "",
            "articleUrl": build_naver_url(complex_no),
            "updatedAt": f"{TODAY} (최근 {latest['date']} / 최고 {peak_date})",
            "_dropRate": drop_rate,
        })

    results.sort(key=lambda x: x["_dropRate"])
    for item in results:
        item.pop("_dropRate", None)

    if peaks_changed:
        save_peaks(peaks)
        print(f"[저장 완료] {PEAKS_FILE} (누적 {len(peaks)}개 단지)")

    return results


def main():
    items = collect_data()
    if items:
        with open(DATA_FILE, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=2)
        print(f"[{TODAY}] 총 {len(items)}개 단지 저장 완료 -> {DATA_FILE}")
    else:
        print("조건에 맞는 단지가 없어 기존 data.json을 유지합니다.")


if __name__ == "__main__":
    main()
