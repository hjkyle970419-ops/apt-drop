import json
import os
import re
import time
import xml.etree.ElementTree as ET
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
import requests

DATA_FILE = "data.json"
PEAKS_FILE = "peaks.json"
META_FILE = "apt_meta.json"
API_KEY = os.environ.get("DATA_GO_KR_KEY", "").strip()

# 1) 실거래가 API
TRADE_API_URLS = [
    "http://apis.data.go.kr/1613000/RTMSDataSvcAptTrade/getRTMSDataSvcAptTrade",
    "https://apis.data.go.kr/1613000/RTMSDataSvcAptTrade/getRTMSDataSvcAptTrade",
]

# 2) 공동주택 단지목록 API (시군구별 -> kaptCode, kaptName)
APT_LIST_URLS = [
    "https://apis.data.go.kr/1613000/AptListService4/getSigunguAptList4",
    "http://apis.data.go.kr/1613000/AptListService4/getSigunguAptList4",
]

# 3) 공동주택 기본정보 API (kaptCode -> hoCnt / kaptdaCnt 세대수)
APT_INFO_URLS = [
    "https://apis.data.go.kr/1613000/AptBasisInfoServiceV6/getAphusBassInfoV6",
    "http://apis.data.go.kr/1613000/AptBasisInfoServiceV6/getAphusBassInfoV6",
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
AREA_MIN = 48.0               # 전용 48㎡ 이상
AREA_MAX = 69.0               # 전용 69㎡ 이하 (20평대)
BUILD_YEAR_MIN = 1997         # 1997년 이후 준공
PRICE_MIN = 9.0               # 최근 거래가 9억 이상
PRICE_MAX = 12.0              # 최근 거래가 12억 이하
MIN_TRADES_6M = 2             # 최근 6개월 거래 2건 이상
MIN_HOUSEHOLDS = 500          # 500세대 이상
KEEP_UNKNOWN_HOUSEHOLDS = True  # 세대수 미매칭 단지 일단 표시 여부 (False로 바꾸면 제외)
PEAK_START_YEAR = 2020

# 3. 알고 있는 네이버 단지번호 등록
NAVER_COMPLEX_MAP = {
    "41465_죽전동_현암마을동성2차": "8174",
}


def load_json(path: str):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def save_json(path: str, data: dict):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def make_complex_id(lawd_cd: str, umd_nm: str, apt_nm: str) -> str:
    return f"{lawd_cd}_{umd_nm}_{apt_nm}".replace(" ", "")


def normalize_name(name: str, dong: str = "") -> str:
    """실거래가 단지명과 공동주택 단지명 매칭을 위한 정규화"""
    s = (name or "").lower()
    s = re.sub(r"\([^)]*\)", "", s)       # 괄호 내용 제거
    s = s.replace("엔에이치에프", "").replace("nhf", "")
    s = s.replace("e-편한세상", "e편한세상")
    s = s.replace("아파트", "")
    s = re.sub(r"[^가-힣a-z0-9]", "", s)  # 공백·특수문자 제거
    d = re.sub(r"[^가-힣a-z0-9]", "", (dong or "").lower())
    if d and s.startswith(d) and len(s) > len(d):
        s = s[len(d):]
    return s


def extract_numbers(name: str) -> list[str]:
    """단지명 내 차수/단지 번호 추출 (예: 2단지 vs 3단지 오매칭 방지)"""
    return re.findall(r"\d+", name or "")


def build_naver_url(complex_no: str) -> str:
    if not complex_no:
        return ""
    return f"https://fin.land.naver.com/complexes/{complex_no}?tab=article&articleSortingType=PRICE_ASC"


def fetch_xml_with_fallback(urls: list[str], params: dict, timeout: int = 15):
    """JSON/XML 응답을 지원하는 공공데이터 API 호출"""
    last_err = None
    for url in urls:
        for _ in range(2):
            try:
                res = requests.get(url, params=params, headers=HEADERS, timeout=timeout)
                if res.status_code != 200:
                    last_err = f"HTTP {res.status_code} ({url}) -> {res.text[:120]}"
                    if res.status_code == 404:
                        break
                    time.sleep(0.3)
                    continue
                return res
            except Exception as e:
                last_err = f"{e} ({url})"
                time.sleep(0.3)
    if last_err:
        print(f"    [상세 오류] {last_err}")
    return None


def fetch_trades(lawd_cd: str, deal_ymd: str):
    """특정 지역(lawd_cd)의 해당 월(YYYYMM) 아파트 매매 실거래가 조회 (취소/직거래 제외)"""
    params = {
        "serviceKey": API_KEY,
        "LAWD_CD": lawd_cd,
        "DEAL_YMD": deal_ymd,
        "numOfRows": 1000,
        "pageNo": 1,
    }
    res = fetch_xml_with_fallback(TRADE_API_URLS, params, timeout=15)
    if res is None:
        print(f"[건너뜀] 실거래가 {lawd_cd} {deal_ymd} 실패")
        return []

    root = ET.fromstring(res.text)
    result_code = root.findtext(".//resultCode")
    if result_code and result_code not in ("00", "000"):
        msg = root.findtext(".//resultMsg") or "알 수 없는 오류"
        print(f"[API 오류] {lawd_cd} {deal_ymd} ({result_code}): {msg}")
        return []

    trades = []
    for item in root.findall(".//item"):
        # 해제(취소) 거래 및 직거래 제외
        cdeal_type = (item.findtext("cdealType") or "").strip()
        dealing_gbn = (item.findtext("dealingGbn") or "").strip()
        if cdeal_type == "O" or dealing_gbn == "직거래":
            continue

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


def fetch_apt_list_for_region(lawd_cd: str):
    """시군구 공동주택 단지목록(kaptCode, kaptName) 조회"""
    items = []
    page = 1
    while True:
        params = {
            "serviceKey": API_KEY,
            "sigunguCode": lawd_cd,
            "numOfRows": 100,
            "pageNo": page,
        }
        res = fetch_xml_with_fallback(APT_LIST_URLS, params, timeout=15)
        if res is None:
            print(f"[공동주택 목록 경고] {lawd_cd} 조회 실패 (활용신청 서비스 버전을 확인하세요)")
            break

        text = res.text.strip()
        if text.startswith("{"):
            try:
                data = res.json()
                body = data.get("response", {}).get("body", {})
                page_items = body.get("items", []) or []
                total_count = int(body.get("totalCount", 0))
                if isinstance(page_items, dict):
                    page_items = page_items.get("item", []) or []
                if isinstance(page_items, dict):
                    page_items = [page_items]
                for it in page_items:
                    items.append({
                        "kaptCode": str(it.get("kaptCode", "")).strip(),
                        "kaptName": str(it.get("kaptName", "")).strip(),
                        "as3": str(it.get("as3", "")).strip(),
                    })
                if len(items) >= total_count or not page_items:
                    break
            except Exception as e:
                print(f"[공동주택 목록 JSON 파싱 오류] {lawd_cd}: {e}")
                break
        else:
            try:
                root = ET.fromstring(text)
                result_code = root.findtext(".//resultCode")
                if result_code and result_code not in ("00", "000"):
                    msg = root.findtext(".//resultMsg") or "알 수 없는 오류"
                    print(f"[공동주택 목록 API 오류] {lawd_cd} ({result_code}): {msg}")
                    break
                total_str = root.findtext(".//totalCount") or "0"
                total_count = int(total_str) if total_str.isdigit() else 0
                xml_items = root.findall(".//item")
                for it in xml_items:
                    items.append({
                        "kaptCode": (it.findtext("kaptCode") or "").strip(),
                        "kaptName": (it.findtext("kaptName") or "").strip(),
                        "as3": (it.findtext("as3") or "").strip(),
                    })
                if len(items) >= total_count or not xml_items:
                    break
            except Exception as e:
                print(f"[공동주택 목록 XML 파싱 오류] {lawd_cd}: {e}")
                break

        page += 1
        if page > 10:
            break
    return lawd_cd, items


def _to_int(val) -> int:
    try:
        n = int(float(str(val).strip()))
        return n if n > 0 else 0
    except (ValueError, TypeError):
        return 0


def fetch_households_by_kapt(kapt_code: str):
    """kaptCode로 세대수 조회 (V6에서 kaptdaCnt가 2배로 나오는 경우를 피해 hoCnt 우선)"""
    params = {
        "serviceKey": API_KEY,
        "kaptCode": kapt_code,
    }
    res = fetch_xml_with_fallback(APT_INFO_URLS, params, timeout=15)
    if res is None:
        return 0

    text = res.text.strip()
    ho_cnt = 0
    kapt_cnt = 0

    if text.startswith("{"):
        try:
            item = res.json().get("response", {}).get("body", {}).get("item", {})
            ho_cnt = _to_int(item.get("hoCnt", 0))
            kapt_cnt = _to_int(item.get("kaptdaCnt", 0))
        except Exception:
            return 0
    else:
        try:
            root = ET.fromstring(text)
            ho_cnt = _to_int(root.findtext(".//hoCnt") or 0)
            kapt_cnt = _to_int(root.findtext(".//kaptdaCnt") or 0)
        except Exception:
            return 0

    # hoCnt가 있으면 우선 사용, 없으면 kaptdaCnt 사용
    if ho_cnt > 0:
        return ho_cnt
    return kapt_cnt


def resolve_households(candidates: dict, lawd_codes: list[str], gu_map: dict):
    """후보 단지들의 세대수를 apt_meta.json 캐시 또는 공동주택 API로 확인"""
    apt_meta = load_json(META_FILE)
    meta_changed = False

    need_cids = [cid for cid in candidates if cid not in apt_meta]
    if not need_cids:
        print("[세대수 확인] 모든 후보 단지가 apt_meta.json 캐시에 있습니다.")
        return apt_meta

    need_codes = sorted({candidates[cid][0]["lawd_cd"] for cid in need_cids})
    print(f"[세대수 확인] 신규 후보 {len(need_cids)}개 -> {len(need_codes)}개 지역구 공동주택 목록 조회 시작")

    apt_list_map = {}
    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = [executor.submit(fetch_apt_list_for_region, code) for code in need_codes]
        for fut in as_completed(futures):
            code, items = fut.result()
            apt_list_map[code] = items
            print(f"  - {gu_map[code]}({code}) 공동주택 목록: {len(items)}개")

    to_fetch_kapt = {}
    for cid in need_cids:
        t0 = candidates[cid][0]
        code = t0["lawd_cd"]
        target_dong = t0["umd_nm"].replace(" ", "")
        target_norm = normalize_name(t0["apt_nm"], target_dong)
        target_nums = extract_numbers(target_norm)

        best_match = None
        region_items = apt_list_map.get(code, [])

        # 1순위: 동 일치 + 정규화 이름 정확히 일치
        for it in region_items:
            it_dong = it["as3"].replace(" ", "")
            it_norm = normalize_name(it["kaptName"], it_dong)
            if it_norm == target_norm and (not it_dong or target_dong in it_dong or it_dong in target_dong):
                best_match = it
                break

        # 2순위: 동 일치 + 단지 번호 일치 + 부분 포함
        if not best_match:
            for it in region_items:
                it_dong = it["as3"].replace(" ", "")
                it_norm = normalize_name(it["kaptName"], it_dong)
                it_nums = extract_numbers(it_norm)
                if (target_dong in it_dong or it_dong in target_dong) and it_norm and target_norm:
                    if target_nums == it_nums and (target_norm in it_norm or it_norm in target_norm):
                        best_match = it
                        break

        if best_match and best_match["kaptCode"]:
            to_fetch_kapt[cid] = best_match
        else:
            print(f"  [세대수 미매칭] {gu_map[code]} {t0['umd_nm']} {t0['apt_nm']}")

    if to_fetch_kapt:
        print(f"  -> 매칭 성공 {len(to_fetch_kapt)}개 단지 세대수 조회 중...")
        with ThreadPoolExecutor(max_workers=4) as executor:
            future_map = {
                executor.submit(fetch_households_by_kapt, info["kaptCode"]): (cid, info)
                for cid, info in to_fetch_kapt.items()
            }
            for fut in as_completed(future_map):
                cid, info = future_map[fut]
                hh = fut.result()
                if hh > 0:
                    apt_meta[cid] = {
                        "kaptCode": info["kaptCode"],
                        "kaptName": info["kaptName"],
                        "households": hh,
                    }
                    meta_changed = True

    if meta_changed:
        save_json(META_FILE, apt_meta)
        print(f"[저장 완료] {META_FILE} (누적 {len(apt_meta)}개 단지)")

    return apt_meta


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
    print("[1/4] 7개 지역구 최근 6개월 실거래가 조회 시작...")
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

    # 2) 1차 조건 필터링 (전용 48~69㎡, 1997년 이후, 최근 거래가 9~12억, 최근 6개월 2건 이상)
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

    print(f"[2/4] 1차 조건 통과 단지 수: {len(candidates)}개")

    # 3) 2차 조건 필터링 (500세대 이상)
    apt_meta = resolve_households(candidates, lawd_codes, gu_map)
    filtered_candidates = {}
    dropped_small = 0
    unknown_count = 0

    for cid, trades in candidates.items():
        hh = apt_meta.get(cid, {}).get("households", 0)
        if hh >= MIN_HOUSEHOLDS:
            filtered_candidates[cid] = trades
        elif 0 < hh < MIN_HOUSEHOLDS:
            dropped_small += 1
        else:
            unknown_count += 1
            if KEEP_UNKNOWN_HOUSEHOLDS:
                filtered_candidates[cid] = trades

    print(
        f"[3/4] 500세대 필터 결과: 통과 {len(filtered_candidates)}개 "
        f"(500세대 미만 제외 {dropped_small}개 / 미매칭 {unknown_count}개)"
    )

    # 4) peaks.json 연동 (역대 최고가)
    peaks = load_json(PEAKS_FILE)
    peaks_changed = False

    missing_cids = [cid for cid in filtered_candidates if cid not in peaks]
    if missing_cids:
        missing_codes = sorted({filtered_candidates[cid][0]["lawd_cd"] for cid in missing_cids})
        print(f"[4/4] 역대 최고가 미등록 {len(missing_cids)}개 단지 -> {len(missing_codes)}개 지역구 과거 조회 시작")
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

        hist_grouped = defaultdict(list)
        for code, trades in hist_cache.items():
            for t in trades:
                if AREA_MIN <= t["area"] <= AREA_MAX:
                    cid = make_complex_id(code, t["umd_nm"], t["apt_nm"])
                    hist_grouped[cid].append(t)

        for cid in missing_cids:
            h_trades = hist_grouped.get(cid, filtered_candidates[cid])
            peak_item = max(h_trades, key=lambda x: x["price_eok"])
            peaks[cid] = {
                "peakPrice": peak_item["price_eok"],
                "peakDate": peak_item["date"],
                "aptName": peak_item["apt_nm"],
            }
            peaks_changed = True
    else:
        print("[4/4] 모든 단지가 peaks.json에 이미 등록되어 있습니다.")

    # 최종 data.json 생성 (하락률 높은순 정렬)
    results = []
    for cid, trades in filtered_candidates.items():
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

        hh = apt_meta.get(cid, {}).get("households", 0)
        hh_label = f"{hh}세대" if hh > 0 else "세대수 미확인"

        pyeong = round(latest["area"] / 2.48)
        complex_no = NAVER_COMPLEX_MAP.get(cid, "")
        drop_rate = ((latest["price_eok"] - peak_price) / peak_price * 100) if peak_price else 0

        results.append({
            "gu": gu_map[latest["lawd_cd"]],
            "dong": latest["umd_nm"],
            "name": f"{latest['apt_nm']} ({latest['build_year']}년 · {hh_label} · {len(trades)}건)",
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
        save_json(PEAKS_FILE, peaks)
        print(f"[저장 완료] {PEAKS_FILE} (누적 {len(peaks)}개 단지)")

    return results


def main():
    items = collect_data()
    if items:
        save_json(DATA_FILE, items)
        print(f"[{TODAY}] 총 {len(items)}개 단지 저장 완료 -> {DATA_FILE}")
    else:
        print("조건에 맞는 단지가 없어 기존 data.json을 유지합니다.")


if __name__ == "__main__":
    main()
