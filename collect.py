import json
import os
import time
import xml.etree.ElementTree as ET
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

TARGET_COMPLEXES = [
    {
        "id": "seongnam_jungang_lottecastle",
        "gu": "성남시 중원구",
        "dong": "중앙동",
        "lawd_cd": "41133",
        "displayName": "단대오거리역 롯데캐슬",
        "dong_keyword": "중앙",
        "name_keyword": "롯데캐슬",
        "area_min": 48,
        "area_max": 69,
        "areaType": "20평대",
        "complexNo": "",
    },
    {
        "id": "dongdaemun_jegi_hanshin",
        "gu": "동대문구",
        "dong": "제기동",
        "lawd_cd": "11230",
        "displayName": "고려대역 제기 한신",
        "dong_keyword": "제기",
        "name_keyword": "한신",
        "area_min": 48,
        "area_max": 69,
        "areaType": "20평대",
        "complexNo": "",
    },
    {
        "id": "yongin_jukjeon_dongsung2",
        "gu": "용인시 수지구",
        "dong": "죽전동",
        "lawd_cd": "41465",
        "displayName": "죽전역 동성 2차",
        "dong_keyword": "죽전",
        "name_keyword": "동성2",
        "area_min": 48,
        "area_max": 69,
        "areaType": "20평대",
        "complexNo": "",
    },
    {
        "id": "hanam_sinjang_ecotown1",
        "gu": "하남시",
        "dong": "신장동",
        "lawd_cd": "41450",
        "displayName": "하남시청역 에코타운1단지",
        "dong_keyword": "신장",
        "name_keyword": "에코타운",
        "area_min": 48,
        "area_max": 69,
        "areaType": "20평대",
        "complexNo": "",
    },
]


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


def fetch_trades(lawd_cd: str, deal_ymd: str):
    """특정 지역(lawd_cd)의 해당 월(YYYYMM) 아파트 매매 실거래가 조회 (고속 재시도)"""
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
        for attempt in range(1, 3):
            try:
                res = requests.get(url, params=params, headers=HEADERS, timeout=10)
                res.raise_for_status()
                break
            except Exception as e:
                last_err = e
                time.sleep(0.5)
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
        y = (item.findtext("dealYear") or "").strip()
        m = (item.findtext("dealMonth") or "").strip().zfill(2)
        d = (item.findtext("dealDay") or "").strip().zfill(2)

        if not amt_str.isdigit():
            continue

        trades.append({
            "apt_nm": apt_nm,
            "umd_nm": umd_nm,
            "price_eok": round(int(amt_str) / 10000, 2),
            "area": float(area_str),
            "date": f"{y}-{m}-{d}",
        })
    return trades


def fetch_region_months(lawd_cd: str, months: list[str]):
    all_trades = []
    for i, ym in enumerate(months, 1):
        all_trades.extend(fetch_trades(lawd_cd, ym))
        if i % 12 == 0:
            print(f"[진행] LAWD_CD {lawd_cd}: {i}/{len(months)}개월 완료")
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


def match_trades(pool, target):
    matched = [
        t for t in pool
        if target["dong_keyword"] in t["umd_nm"]
        and target["name_keyword"] in t["apt_nm"]
        and target["area_min"] <= t["area"] <= target["area_max"]
    ]
    matched.sort(key=lambda x: x["date"], reverse=True)
    return matched


def build_naver_url(complex_no: str) -> str:
    if not complex_no:
        return ""
    return f"https://new.land.naver.com/complexes/{complex_no}?a=APT&e=RETAIL&tradeType=A1"


def collect_data():
    if not API_KEY:
        raise RuntimeError("DATA_GO_KR_KEY 환경변수가 설정되지 않았습니다. GitHub Secrets를 확인하세요.")

    peaks = load_peaks()
    peaks_changed = False

    # 1) peaks.json에 없는 단지는 최초 1회 병렬로 2020년~현재 최고가 조회
    missing_targets = [t for t in TARGET_COMPLEXES if t["id"] not in peaks]
    if missing_targets:
        print(f"[초기화] 역대 최고가 미등록 단지 {len(missing_targets)}개 -> 2020년~현재 병렬 조회 시작")
        all_months = get_months_since(2020, 1)
        hist_codes = sorted({t["lawd_cd"] for t in missing_targets})
        hist_cache = {}

        with ThreadPoolExecutor(max_workers=len(hist_codes)) as executor:
            futures = [executor.submit(fetch_region_months, code, all_months) for code in hist_codes]
            for fut in as_completed(futures):
                code, trades = fut.result()
                hist_cache[code] = trades
                print(f"[초기화 완료] LAWD_CD {code}: 총 {len(trades)}건 수집")

        for target in missing_targets:
            matched = match_trades(hist_cache.get(target["lawd_cd"], []), target)
            if matched:
                peak_item = max(matched, key=lambda x: x["price_eok"])
                peaks[target["id"]] = {
                    "peakPrice": peak_item["price_eok"],
                    "peakDate": peak_item["date"],
                    "aptName": peak_item["apt_nm"],
                }
                peaks_changed = True
                print(f"[역대 최고가 등록] {target['displayName']}: {peak_item['price_eok']}억 ({peak_item['date']})")
            else:
                print(f"[초기화 경고] 매칭 거래 없음: {target['displayName']}")

    # 2) 평소 실행: 최근 6개월만 병렬 조회
    recent_months = get_recent_months(6)
    lawd_codes = sorted({c["lawd_cd"] for c in TARGET_COMPLEXES})
    cache = {}

    with ThreadPoolExecutor(max_workers=len(lawd_codes)) as executor:
        futures = [executor.submit(fetch_region_months, code, recent_months) for code in lawd_codes]
        for fut in as_completed(futures):
            code, trades = fut.result()
            cache[code] = trades
            print(f"[최근 조회 완료] LAWD_CD {code}: {len(trades)}건 수집")

    results = []
    for target in TARGET_COMPLEXES:
        matched = match_trades(cache.get(target["lawd_cd"], []), target)
        found = sorted({(t["umd_nm"], t["apt_nm"], t["area"]) for t in matched})
        print(f"[매칭 확인] {target['displayName']} (20평대) -> {len(matched)}건 / 목록: {found[:10]}")

        if not matched:
            continue

        latest = matched[0]
        recent_peak = max(matched, key=lambda x: x["price_eok"])

        saved_peak = peaks.get(target["id"], {})
        peak_price = saved_peak.get("peakPrice", 0)
        peak_date = saved_peak.get("peakDate", "")

        if recent_peak["price_eok"] > peak_price:
            peak_price = recent_peak["price_eok"]
            peak_date = recent_peak["date"]
            peaks[target["id"]] = {
                "peakPrice": peak_price,
                "peakDate": peak_date,
                "aptName": recent_peak["apt_nm"],
            }
            peaks_changed = True
            print(f"[신고가 갱신] {target['displayName']}: {peak_price}억 ({peak_date})")

        pyeong = round(latest["area"] / 2.48)
        complex_no = target.get("complexNo", "").strip()

        results.append({
            "gu": target["gu"],
            "dong": latest["umd_nm"],
            "name": f"{latest['apt_nm']} (실거래)",
            "areaType": target["areaType"],
            "areaPyeong": pyeong,
            "peakPrice": peak_price,
            "currentPrice": latest["price_eok"],
            "recent3mPrice": latest["price_eok"],
            "complexNo": complex_no,
            "articleNo": "",
            "articleUrl": build_naver_url(complex_no),
            "updatedAt": f"{TODAY} (최근 {latest['date']} / 최고 {peak_date})",
        })

    if peaks_changed:
        save_peaks(peaks)
        print(f"[저장 완료] {PEAKS_FILE}")

    return results


def main():
    items = collect_data()
    if items:
        with open(DATA_FILE, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=2)
        print(f"[{TODAY}] {len(items)}건 저장 완료 -> {DATA_FILE}")
    else:
        print("저장할 매칭 데이터가 없어 기존 data.json을 유지합니다.")


if __name__ == "__main__":
    main()
