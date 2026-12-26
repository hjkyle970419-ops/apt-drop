import json
import os
from datetime import datetime, timedelta, timezone

DATA_FILE = "data.json"
KST = timezone(timedelta(hours=9))
TODAY = datetime.now(KST).strftime("%Y-%m-%d")

# 관심 단지 목록 (complexNo를 채워 관리)
TARGET_COMPLEXES = [
    {"gu": "강동구", "dong": "천호동", "name": "예시 단지", "complexNo": "", "peakPrice": 12.5},
]


def load_existing():
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return []


def collect_data():
    # TODO: 여기에 국토교통부 실거래가 API 또는 허가된 데이터 소스 조회 로직 연결
    # 현재는 기존 data.json을 유지하고 updatedAt만 오늘 날짜로 갱신합니다.
    items = load_existing()
    for item in items:
        item["updatedAt"] = TODAY
    return items


def main():
    items = collect_data()
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)
    print(f"[{TODAY}] {len(items)}건 저장 완료 -> {DATA_FILE}")


if __name__ == "__main__":
    main()
