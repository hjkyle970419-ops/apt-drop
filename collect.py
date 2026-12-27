import json
import os
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
import requests

DATA_FILE = "data.json"
API_KEY = os.environ.get("DATA_GO_KR_KEY", "").strip()
API_URLS = [
    "https://apis.data.go.kr/1613000/RTMSDataSvcAptTrade/getRTMSDataSvcAptTrade",
    "http://apis.data.go.kr/1613000/RTMSDataSvcAptTrade/getRTMSDataSvcAptTrade",
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "application/xml,text/xml;q=0.9,*/*;q=0.8",
    "Connection": "close",
}

KST = timezone(timedelta(hours=9))
NOW = datetime.now(KST)
TODAY = NOW.strftime("%Y-%m-%d")

# 테스트할 4개 단지 목록 (전용면적 48~69㎡ = 20평대)
TARGET_COMPLEXES = [
    {
        "gu": "성남시 중원구",
        "dong": "중앙동",
        "lawd_cd": "41133",
        "displayName": "단대오거리역 롯데캐슬",
        "dong_keyword": "중앙",
        "name_keyword": "롯데캐슬",
        "area_min": 48,
        "area_max": 69,
        "areaType": "20평대",
        "peakPrice": 0,
        "complexNo": "",
        "articleNo": "",
        "articleUrl": ""
    },
    {
        "gu": "동대문구",
        "dong": "제기동",
        "lawd_cd": "11230",
        "displayName": "고려대역 제기 한신",
        "dong_keyword": "제기",
        "name_keyword": "한신",
        "area_min": 48,
        "area_max": 69,
        "areaType": "20평대",
        "peakPrice": 0,
        "complexNo": "",
        "articleNo": "",
        "articleUrl": ""
    },
    {
        "gu": "용인시 수지구",
        "dong": "죽전동",
        "lawd_cd": "41465",
        "displayName": "죽전역 동성 2차",
        "dong_keyword": "죽전",
        "name_keyword": "동성",
        "area_min": 48,
        "area_max": 69,
        "areaType": "20평대",
        "peakPrice": 0,
        "complexNo": "",
        "articleNo": "",
        "articleUrl": ""
    },
    {
        "gu": "하남시",
        "dong": "신장동",
        "lawd_cd": "41450",
        "displayName": "하남시청역 에코타운1단지",
        "dong_keyword": "신장",
        "name_keyword": "에코타운",
        "area_min": 48,
        "area_max": 69,
        "areaType": "20평대",
        "peakPrice": 0,
        "complexNo": "",
        "articleNo": "",
        "articleUrl": ""
    },
]


def fetch_trades(lawd_cd: str, deal_ymd: str):
    """특정 지역(lawd_cd)의 해당 월(YYYYMM) 아파트 매매 실거래가 조회"""
    params = {
        "serviceKey": API_KEY,
        "LAWD_CD": lawd_cd,
        "DEAL_YMD": deal_ymd,
        "numOfRows": 1000,
        "pageNo": 1,
    }

    last_err = None
    res = None

    for url in API_URLS:
        for attempt in range(1, 4):
            try:
                res = requests.get(url, params=params, headers=HEADERS, timeout=20)
                res.raise_for_status()
                break
            except Exception as e:
                last_err = e
                print(f"[재시도 {attempt}/3] {lawd_cd} {deal_ymd} 실패: {e}")
                time.sleep(2 * attempt)
        if res is not None and res.ok:
            break

    if res is None or not res.ok:
        raise RuntimeError(f"{lawd_cd} {deal_ymd} 조회 최종 실패: {last_err}")

    root = ET.fromstring(res.text)
    result_code = root.findtext(".//resultCode")
    if result_code and result_code not in ("00", "000"):
        msg = root.findtext(".//resultMsg") or "알 수 없는 오류"
        raise RuntimeError(f"API 오류 ({result_code}): {msg}")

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


def get_recent_months(count=12):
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

    months = get_recent_months(12)
    lawd_codes = sorted({c["lawd_cd"] for c in TARGET_COMPLEXES})
    cache = {}

    for code in lawd_codes:
        all_trades = []
        for ym in months:
            all_trades.extend(fetch_trades(code, ym))
            time.sleep(0.4)
        cache[code] = all_trades
        print(f"[LAWD_CD {code}] 최근 {len(months)}개월 거래 {len(all_trades)}건 수집")

    results = []
    for target in TARGET_COMPLEXES:
        pool = cache.get(target["lawd_cd"], [])
        matched = [
            t for t in pool
            if target["dong_keyword"] in t["umd_nm"]
            and target["name_keyword"] in t["apt_nm"]
            and target["area_min"] <= t["area"] <= target["area_max"]
        ]
        matched.sort(key=lambda x: x["date"], reverse=True)

        # 로그에서 실제 단지명과 20평대 전용면적 확인용
        found = sorted({(t["umd_nm"], t["apt_nm"], t["area"]) for t in matched})
        print(f"[매칭 확인] {target['displayName']} (20평대) -> {len(matched)}건 / 목록: {found[:10]}")

        if not matched:
            continue

        latest = matched[0]
        peak_price = target["peakPrice"] or max(t["price_eok"] for t in matched)
        pyeong = round(latest["area"] / 2.48)

        results.append({
            "gu": target["gu"],
            "dong": latest["umd_nm"],
            "name": f"{latest['apt_nm']} (실거래)",
            "areaType": target["areaType"],
            "areaPyeong": pyeong,
            "peakPrice": peak_price,
            "currentPrice": latest["price_eok"],
            "recent3mPrice": latest["price_eok"],
            "complexNo": target["complexNo"],
            "articleNo": target["articleNo"],
            "articleUrl": target["articleUrl"],
            "updatedAt": f"{TODAY} (최근 거래 {latest['date']})",
        })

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
