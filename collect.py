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

# 조회할 관심 단지 목록
# 주요 자치구 코드: 강동구 11740 / 중랑구 11260 / 송파구 11710 / 강남구 11680 / 마포구 11440 / 노원구 11350
TARGET_COMPLEXES = [
    {
        "gu": "강동구",
        "dong": "천호동",
        "lawd_cd": "11740",
        "name": "천호삼성",
        "area_min": 58,
        "area_max": 61,
        "areaType": "20평대",
        "areaPyeong": 24,
        "peakPrice": 0,
        "complexNo": "",
        "articleNo": "",
        "articleUrl": ""
    },
]


def fetch_trades(lawd_cd: str, deal_ymd: str):
    """특정 자치구(lawd_cd)의 해당 월(YYYYMM) 아파트 매매 실거래가 조회 (재시도 포함)"""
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
                print(f"[재시도 {attempt}/3] {deal_ymd} 요청 실패 ({url}): {e}")
                time.sleep(2 * attempt)
        if res is not None and res.ok:
            break

    if res is None or not res.ok:
        raise RuntimeError(f"{deal_ymd} 조회 최종 실패: {last_err}")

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
            time.sleep(0.5)
        cache[code] = all_trades
                found = sorted({
            (t["umd_nm"], t["apt_nm"], t["area"])
            for t in all_trades
            if "천호" in t["umd_nm"] and "삼성" in t["apt_nm"]
        })
        print(f"[단지명 확인] {found}")

    results = []
    for target in TARGET_COMPLEXES:
        matched = [
            t for t in cache.get(target["lawd_cd"], [])
            if target["name"] in t["apt_nm"]
            and target["area_min"] <= t["area"] <= target["area_max"]
        ]
        matched.sort(key=lambda x: x["date"], reverse=True)

        if not matched:
            print(f"[경고] 매칭 거래 없음: {target['name']}")
            continue

        latest_price = matched[0]["price_eok"]
        peak_price = target["peakPrice"] or max(t["price_eok"] for t in matched)

        results.append({
            "gu": target["gu"],
            "dong": target["dong"],
            "name": f"{target['name']} (실거래 기준)",
            "areaType": target["areaType"],
            "areaPyeong": target["areaPyeong"],
            "peakPrice": peak_price,
            "currentPrice": latest_price,
            "recent3mPrice": latest_price,
            "complexNo": target["complexNo"],
            "articleNo": target["articleNo"],
            "articleUrl": target["articleUrl"],
            "updatedAt": f"{TODAY} (최근 거래 {matched[0]['date']})",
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
