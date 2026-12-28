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

# 3) 공동주택 기본정보 API (kaptCode -> kaptdaCnt 세대수)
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
    {"lawd_cd": "41135",
