#!/usr/bin/env python3
"""
Korean apartment complex listing (매물) puller.

Pulls current listings for one apartment complex from three agent
listing networks that are reachable without login, and merges them
into one deduped report split by 매매/전세/월세.

Sources (all discovered/reverse-engineered manually, see NOTES.md):
  - NEONET   (m.neonet.co.kr)      - best 매매/월세 coverage
  - Tencomz  (nhp.ten.co.kr)       - best 전세 coverage, most complete overall
  - Hanbang  (search.karhanbang.com) - thin coverage, useful as cross-check

Naver, Zigbang, KB부동산 are NOT reachable (blocked/JS-only) - not attempted here.
There is no known way to pull 부동산포스(dooinsoft) listings; they have no
public search endpoint of their own.

Usage (아파트 - named-complex mode):
    python3 pipeline.py "목동신시가지13단지" --region 1147010100
    python3 pipeline.py "목동신시가지11단지"          # region cached, see COMPLEX_CACHE
    python3 pipeline.py "아무단지" --region 4111310300 --json out.json

Usage (빌라/다세대/원룸/상가 등 - region-wide mode, no named complex to resolve):
    python3 pipeline.py --region-only --region 1165010100 --type 주택
    python3 pipeline.py --region-only --region 1165010100 --type 원룸 --json villa_out.json

    Villas etc. have no "단지" to search by name, so this mode just pulls
    everything Tencomz has tagged with the given region code and property
    type. --type must be one of TENCOMZ_TYPES below - "빌라" is NOT a valid
    value on Tencomz (그 이름으로는 지역필터가 씹히고 전국 매물이 섞여 나옴);
    다세대/연립주택은 "주택" 카테고리로 나온다.
    Only Tencomz supports this mode currently (NEONET/Hanbang region-wide
    browsing wasn't reverse-engineered - see README).

Finding --region (10-digit 법정동코드, same value Naver/NEONET/Tencomz all use):
  - If --region is omitted in named-complex mode, the script tries
    COMPLEX_CACHE / REGION_CACHE, then NEONET's live search (prints the
    resolved code so you can add it to the cache for next time).
  - For a brand new area with no complex to search by name (region-only
    mode), download the government's 법정동코드 table and grep it - this is
    far more reliable than guessing the code by hand (guessing wrongly does
    NOT error, it silently returns unrelated nationwide listings):
        curl -s https://raw.githubusercontent.com/WooilJeong/PublicDataReader/main/PublicDataReader/raw/code_bdong.json -o code_bdong.json
        python3 -c "
import json
d = json.load(open('code_bdong.json', encoding='utf-8'))
for i in range(len(d['법정동코드'])):
    if d['시군구명'][str(i)]=='서초구' and '방배' in str(d['읍면동명'].get(str(i),'')):
        print(d['법정동코드'][str(i)], d['읍면동명'][str(i)], d['말소일자'].get(str(i)))
"
"""
import argparse
import json
import re
import subprocess
import sys
import time
import urllib.parse
import uuid

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
PYEONG = 3.305785

# Cache of already-resolved complex/region codes so repeat queries skip the
# resolution round-trip. Add to this as new complexes get resolved.
COMPLEX_CACHE = {
    "목동신시가지13단지": {"region_cd": "1147010100", "neonet_complex_cd": "A0001277", "tencomz_aptno": "438", "asil_code": "3278"},
    "목동신시가지11단지": {"region_cd": "1147010100", "neonet_complex_cd": "A0001507", "tencomz_aptno": "22959", "asil_code": "3276"},
    "목동신시가지12단지": {"region_cd": "1147010100", "neonet_complex_cd": "A0008099", "tencomz_aptno": "666", "asil_code": "3277"},
    "목동힐스테이트": {"region_cd": "1147010100", "neonet_complex_cd": "A1006461", "tencomz_aptno": "108438", "asil_code": "20336186"},
    "래미안목동아델리체": {"region_cd": "1147010100", "neonet_complex_cd": "A0037207", "tencomz_aptno": "121979", "asil_code": "1500060913"},
    "디큐브시티": {"region_cd": "1153010100", "neonet_complex_cd": "A0033011", "asil_code": "20141047"},
    # 신트리 1·3단지, 신정현대5차 (양천구 신정동). 신트리2단지는 SH 공공임대(698세대)라
    # 매매·전세 매물이 없어 뺐다(2026-12-07, 사용자 확인).
    "신트리1단지": {"region_cd": "1147010100", "neonet_complex_cd": "A0001515", "tencomz_aptno": "672", "asil_code": "3294"},
    "신트리3단지": {"region_cd": "1147010100", "neonet_complex_cd": "A0011048", "tencomz_aptno": "3443", "asil_code": "3295"},
    "신정현대5차": {"region_cd": "1147010100", "neonet_complex_cd": "A0001516", "tencomz_aptno": "441", "asil_code": "3293"},
}

# 법정동코드 cache for region-only mode (no named complex), so a known area
# doesn't need re-resolving via the government code table each time.
REGION_CACHE = {
    "방배동": "1165010100",
    "신정동": "1147010100",
}

# Tencomz's rletTypeNm accepts exactly these Korean labels (from
# rletTypeNmToCode() in the site's own JS - anything else is silently
# accepted but does NOT filter by region correctly, e.g. "빌라" is invalid
# and returns nationwide filler content instead of erroring).
TENCOMZ_TYPES = ["아파트", "오피스텔", "분양권", "주택", "토지", "원룸", "상가", "사무실", "공장", "재개발", "건물"]


CURL_TIMEOUT_ARGS = ["--connect-timeout", "15", "--max-time", "60"]
SUBPROCESS_TIMEOUT = 70


def curl_get(url, extra_headers=None):
    cmd = ["curl", "-s", "-A", UA, *CURL_TIMEOUT_ARGS]
    for h in (extra_headers or []):
        cmd += ["-H", h]
    cmd.append(url)
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=SUBPROCESS_TIMEOUT).stdout
    except subprocess.TimeoutExpired:
        return ""


def curl_post(url, data_str, extra_headers=None):
    cmd = ["curl", "-s", "-A", UA, *CURL_TIMEOUT_ARGS, "-H", "Content-Type: application/x-www-form-urlencoded"]
    for h in (extra_headers or []):
        cmd += ["-H", h]
    cmd += ["--data-binary", data_str, url]
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=SUBPROCESS_TIMEOUT).stdout
    except subprocess.TimeoutExpired:
        return ""


def to_utf8(euc_kr_bytes_text):
    """curl -s already returns text via python's default decode attempt (usually
    latin-1/mojibake for EUC-KR pages since curl doesn't know the charset).
    We instead fetch raw bytes and decode explicitly for EUC-KR pages."""
    raise NotImplementedError  # unused; see fetch_neonet_raw which handles bytes directly


def curl_get_bytes(url):
    cmd = ["curl", "-s", "-A", UA, *CURL_TIMEOUT_ARGS, url]
    try:
        return subprocess.run(cmd, capture_output=True, timeout=SUBPROCESS_TIMEOUT).stdout
    except subprocess.TimeoutExpired:
        return b""


# ---------------------------------------------------------------------------
# NEONET (m.neonet.co.kr) - EUC-KR encoded, unauthenticated on mobile subdomain
# ---------------------------------------------------------------------------

# NEONET 은 연속 요청이 많으면 HTTP 200 으로 UTF-8 안내 페이지("요청 제한 / 요청이 너무
# 많습니다. 잠시 후 다시 시도해 주세요.")를 돌려준다. 예전 코드는 이걸 "매물 0건"으로
# 읽어, 목동 11·12단지를 받은 직후부터 디큐브·힐스테이트·아델리체·신트리 등의 NEONET
# 행이 빌드마다 조용히 사라졌다(2026-12-07 신트리1단지 101동 9.3억 누락으로 발견).
_NEONET_LIMIT_MARK = "요청이 너무 많습니다".encode("utf-8")
# 2026-12-07 실측: 요청 간격 0.2초(예전)와 0.6초 모두 30여 건 만에 제한에 걸렸고, 제한은 3~10분
# 이상 이어졌다(제한 중에 30~120초 간격으로 재시도해도 풀리지 않는 경우가 있었다).
# 그래서 모든 NEONET 요청 사이에 최소 간격을 두고, 제한되면 길게 쉰다.
NEONET_MIN_GAP = 3.0                    # 초. 모든 NEONET 요청 사이 최소 간격(프로세스 전체)
NEONET_RETRY_WAITS = (120, 240, 480)    # 초. 제한 응답이 오면 이만큼씩 쉬고 같은 요청을 다시 보낸다
_neonet_state = {"last": 0.0, "dead": False}


class NeonetThrottled(RuntimeError):
    """재시도 끝에도 NEONET 이 요청 제한을 풀지 않았다."""


def _neonet_get(url):
    """NEONET 페이지를 받는다. 요청 제한 안내가 오면 길게 쉰 뒤 다시 시도하고, 끝내 막히면
    NeonetThrottled 를 올려 '0건'으로 오인하지 않게 한다. 한 번 포기하면 이 프로세스에서는
    NEONET 을 더 부르지 않아(단지마다 14분씩 기다리지 않도록) 나머지 소스만으로 진행한다."""
    if _neonet_state["dead"]:
        raise NeonetThrottled("이 실행에서는 NEONET 을 포기함")
    for wait in (*NEONET_RETRY_WAITS, None):
        gap = NEONET_MIN_GAP - (time.monotonic() - _neonet_state["last"])
        if gap > 0:
            time.sleep(gap)
        body = curl_get_bytes(url)
        _neonet_state["last"] = time.monotonic()
        if _NEONET_LIMIT_MARK not in body:
            return body
        if wait is None:
            _neonet_state["dead"] = True
            raise NeonetThrottled(url)
        print(f"  [neonet] 요청 제한 응답 - {wait}초 쉬고 재시도", file=sys.stderr, flush=True)
        time.sleep(wait)


def neonet_resolve(complex_name):
    """Returns (region_cd, complex_cd) by querying NEONET's live search-as-you-type
    endpoint. Search text must be sent EUC-KR encoded (site is EUC-KR)."""
    q = urllib.parse.quote(complex_name.encode("euc-kr"))
    url = f"https://m.neonet.co.kr/novo-mobile/view/main/inc_SearchComplex.neo?search_text={q}"
    body = _neonet_get(url).decode("euc-kr", errors="ignore")
    m = re.search(r"region_cd=(\d+)&complex_cd=([A-Za-z0-9]+)", body)
    if not m:
        return None, None
    return m.group(1), m.group(2)


def neonet_fetch(region_cd, complex_cd, max_pages=30):
    """Paginate NEONET's OfferingsList.neo until an empty page. Returns raw
    parsed rows (NOT deduped - same physical unit re-appears once per day it
    was re-confirmed by the agent).

    NEONET's mobile listing feed is split by offer_gbn: "P" returns 매매+월세,
    "L" returns 전세 - there is no single "all trade types" value. Fetching
    only "P" (as this used to) silently drops every 전세 listing. Fetch both
    and merge."""
    rows = []
    for offer_gbn in ("P", "L"):
        for page in range(1, max_pages + 1):
            url = (
                "https://m.neonet.co.kr/novo-mobile/view/offerings/OfferingsList.neo"
                f"?offerings_gbn=AT&offer_gbn={offer_gbn}&region_cd={region_cd}&complex_cd={complex_cd}&page={page}"
            )
            try:
                html = _neonet_get(url).decode("euc-kr", errors="ignore")
            except NeonetThrottled:
                print(f"  [neonet] 경고: 요청 제한이 풀리지 않아 {complex_cd} 수집을 중단합니다 "
                      f"(offer_gbn={offer_gbn} page={page}, 지금까지 {len(rows)}건)", file=sys.stderr, flush=True)
                return rows
            blocks = html.split('class="offer_contents"')[1:]
            if not blocks:
                break
            for b in blocks:
                # dong label isn't always numeric - 디큐브시티 등 주상복합은 "A동"/"B동"처럼
                # 알파벳을 쓴다. 숫자든 문자든 "...동</p>" 앞의 마지막 토큰을 잡는다.
                dong = re.search(r'([A-Za-z0-9]+동)\s*</p>', b)
                trade = re.search(r'offer_prc[^>]*>\s*([가-힣]+)\s+([\d,]+)(?:\s*/\s*([\d,]+))?만', b)
                area = re.search(r'>\s*([\d.]+)\s*\n?\s*/([\d.]+)㎡,\s*\n?\s*([^\n,]+?)\s*,\s*([가-힣]+)\s*\n', b)
                # NEONET's floor text is e.g. "중층/15층" or "3층/15층" - strip to bare "N/M"
                # so it matches Tencomz's plain "3/15" and the report's added "층" suffix
                # doesn't double up.
                note = re.search(r'font-size:14px;">([^<]+)</p>', b)
                date = re.search(r'확인\s*([\d.]+)', b)
                if not (dong and trade and area):
                    continue
                floor_raw = area.group(3).strip()
                floor_nums = re.findall(r'\d+', floor_raw)
                floor_norm = "/".join(floor_nums) if len(floor_nums) == 2 else floor_raw
                # "중층/15층" 같은 글자 층은 "중/15"로 ('층' 글자 없이 asil·써브와 같은 표기)
                head, _, tail = floor_raw.partition("/")
                if len(floor_nums) < 2 and head.strip() in ("저층", "중층", "고층", "저", "중", "고"):
                    floor_norm = _floor_label(head, "".join(re.findall(r"\d+", tail))).rstrip("/")
                rows.append({
                    "source": "neonet", "dong": dong.group(1), "trade": trade.group(1),
                    "price1": trade.group(2).replace(",", ""),
                    "price2": trade.group(3).replace(",", "") if trade.group(3) else None,
                    "supply": float(area.group(1)), "exclusive": float(area.group(2)),
                    "floor": floor_norm, "dir": area.group(4),
                    "note": note.group(1).strip() if note else "",
                    "date": date.group(1).rstrip(".") if date else "",
                })
    return rows


# ---------------------------------------------------------------------------
# Tencomz (nhp.ten.co.kr) - UTF-8, ASP.NET WebForms pagination via __doPostBack
# ---------------------------------------------------------------------------

def tencomz_resolve_aptno(region_cd, complex_name):
    """Fetch the region's default apartment listing page and grep the facet
    sidebar for PerAptNoLink(<aptNo>) matching the complex name. Tencomz
    sometimes suffixes the label (e.g. "디큐브시티" is listed as
    "디큐브시티(주상복합)"), so this matches by substring, not exact - returns
    (aptno, matched_label) so callers can flag it if the label differs from
    what was asked for."""
    url = (
        "http://nhp.ten.co.kr/Pages/maemul/maemul_List.aspx"
        f"?rletTypeNm={urllib.parse.quote('아파트')}&cortarNo={region_cd}"
    )
    html = curl_get(url)
    m = re.search(rf'PerAptNoLink\((\d+)\);">([^<]*{re.escape(complex_name)}[^<]*)</li>', html)
    return (m.group(1), m.group(2)) if m else (None, None)


def _get_val(html, field_id):
    m = re.search(rf'id="{field_id}"[^>]*value="([^"]*)"', html)
    return m.group(1) if m else ""


def _tencomz_paginate(url, max_pages):
    html = curl_get(url)
    pages = re.findall(r"__doPostBack\('ctl00\$Content\$ctl00','(\d+)'\)", html)
    maxpage = min(max(int(p) for p in pages), max_pages) if pages else 1

    all_html = [html]
    for pagenum in range(2, maxpage + 1):
        data = urllib.parse.urlencode({
            "__EVENTTARGET": "ctl00$Content$ctl00",
            "__EVENTARGUMENT": str(pagenum),
            "__VIEWSTATE": _get_val(html, "__VIEWSTATE"),
            "__VIEWSTATEGENERATOR": _get_val(html, "__VIEWSTATEGENERATOR"),
            "__EVENTVALIDATION": _get_val(html, "__EVENTVALIDATION"),
        })
        html = curl_post(url, data)
        all_html.append(html)
        time.sleep(0.2)
    return all_html


def _tencomz_parse_blocks(all_html, id_pattern, need_dong=True):
    rows = []
    for page_html in all_html:
        parts = re.split(r'<td rowspan="2" class="SaleType BottomLine">', page_html)[1:]
        for p in parts:
            trade_m = re.search(r'<div class="Inner">\s*(매매|전세|월세)', p)
            id_m = re.search(id_pattern, p)
            name_m = re.search(r'title="([^"]+)"\s*style="cursor:pointer;"\s*onclick="SaleListClick', p)
            date_m = re.search(r'Mark4"[^>]*>\s*<img[^>]*/>\s*([\d.]+)', p)
            area_m = re.search(r'공급면적\s*([\d.]+)㎡.*?전용면적\s*([\d.]+)㎡', p, re.DOTALL)
            dong_m = re.search(r'DongView02">\s*<div class="Inner">\s*\n?\s*([^\n<]+)', p)
            floor_m = re.search(r'class="Number2">\s*<div class="Inner">\s*\n?\s*([\d]+\s*/\s*[\d]+)', p)
            price_cell_m = re.search(r'class="Number">\s*(.*?)</td>', p, re.DOTALL)
            price1 = price2 = None
            if price_cell_m:
                cands = re.findall(r'<strong>([\d,]+)(?:/(\d+))?</strong>', price_cell_m.group(1))
                best = next((c for c in cands if c[1] and c[1] != "0"), cands[0] if cands else None)
                if best:
                    price1 = best[0].replace(",", "")
                    price2 = best[1] if (best[1] and best[1] != "0") else None
            desc_m = re.search(r'class="Text" title="([^"]*)"', p)
            if not (trade_m and id_m and area_m and (dong_m or not need_dong)):
                continue
            rows.append({
                "source": "tencomz", "id": id_m.group(1), "trade": trade_m.group(1),
                "name": name_m.group(1) if name_m else "",
                "date": date_m.group(1) if date_m else "",
                "supply": float(area_m.group(1)), "exclusive": float(area_m.group(2)),
                "dong": dong_m.group(1).strip() if dong_m else "-",
                "floor": floor_m.group(1).replace(" ", "") if floor_m else "",
                "price1": price1, "price2": price2,
                "note": desc_m.group(1) if desc_m else "",
            })
    # dedupe by offeringsId first (Tencomz issues a fresh id each daily re-confirm)
    return list({r["id"]: r for r in rows}.values())


def tencomz_fetch(region_cd, aptno, max_pages=30):
    """Named-complex mode (아파트 등 - has a resolvable aptNo)."""
    url = (
        "http://nhp.ten.co.kr/Pages/maemul/maemul_List.aspx"
        f"?rletTypeNm={urllib.parse.quote('아파트')}&cortarNo={region_cd}&aptNo={aptno}&danjuclik=Y"
    )
    all_html = _tencomz_paginate(url, max_pages)
    return _tencomz_parse_blocks(all_html, rf"SaleListClick\('(\d+)','{aptno}',")


def tencomz_fetch_region(region_cd, rletype, max_pages=30):
    """Region-wide mode for property types with no complex to resolve
    (주택=빌라/다세대/연립, 원룸, 상가, 사무실, 건물 등). Returns everything
    Tencomz has tagged with this exact region_cd - each row's 'name' field
    is the building/listing headline since there's no complex name to group
    by. See TENCOMZ_TYPES for valid rletype values."""
    if rletype not in TENCOMZ_TYPES:
        raise ValueError(f"'{rletype}' is not a valid Tencomz rletTypeNm - use one of {TENCOMZ_TYPES}")
    url = (
        "http://nhp.ten.co.kr/Pages/maemul/maemul_List.aspx"
        f"?rletTypeNm={urllib.parse.quote(rletype)}&cortarNo={region_cd}"
    )
    all_html = _tencomz_paginate(url, max_pages)
    id_pattern = rf"SaleListClick\('(\d+)','(\d+)','0','{region_cd}','{rletype}','[가-힣]+'"
    return _tencomz_parse_blocks(all_html, id_pattern, need_dong=False)


# ---------------------------------------------------------------------------
# Hanbang / 한국공인중개사협회 (search.karhanbang.com) - clean JSON API
# ---------------------------------------------------------------------------

def hanbang_fetch(complex_name, outmax=50):
    q = urllib.parse.quote(complex_name)
    url = (
        "https://search.karhanbang.com/srch_resultjson"
        f"?w=search_total_list&q={q}&section=mamul&pagenum=1&outmax={outmax}"
    )
    body = curl_get(url)
    try:
        data = json.loads(body)
        items = data["section_list"][0]["section"][0].get("att_list", [])
    except (KeyError, IndexError, json.JSONDecodeError):
        return []
    rows = []
    for it in items:
        if not isinstance(it, dict):
            continue
        # Hanbang gives both pyung (gong_pyung/jun_pyung) and ㎡ (jun_meter) directly -
        # use jun_meter as-is rather than re-deriving from jun_pyung, more accurate.
        rows.append({
            "source": "hanbang", "trade": it.get("gure_nm"), "dong": (it.get("danji_dong_nm") or "") + "동",
            "floor": f"{it.get('curr_floor')}/{int(float(it.get('total_floor', 0)))}",
            "gong_pyung": it.get("gong_pyung"), "jun_pyung": it.get("jun_pyung"),
            "jun_meter": it.get("jun_meter"),
            "amt_sell": it.get("amt_sell"), "amt_guar": it.get("amt_guar"), "amt_month": it.get("amt_month"),
            "date": it.get("show_confirm_date"), "note": it.get("feature"),
            "company": it.get("company"), "hp": it.get("hp"),
        })
    return rows


# ---------------------------------------------------------------------------
# asil (asil.kr) - aggregates Naver's listing pool, so it catches agent
# listings that NEONET/Tencomz/Hanbang miss (Naver itself is hard-blocked,
# but asil proxies it through its own JSON API). Reverse-engineered:
#   apt code:  https://asil.kr/asil/include/apt_li.jsp?code=<법정동코드>
#              (parse searchApt(this,<asilCode>,'<name>',...) from the HTML)
#   listings:  https://realty.asil.kr/api_asil/data_sale_of_apt.aspx?...
#              &dealmode=A01(매매)|B01(전세)|B02,B03(월세+단기) -> list_result[]
# ---------------------------------------------------------------------------

# Constant premium-exclusion param baked into asil's own front-end JS; the
# listing API returns an empty shell without it.
ASIL_PREMINUM = "-25940,-22763"


def asil_resolve_code(region_cd, complex_name):
    """Look up asil's internal building code for a complex by 법정동코드 +
    name substring. Returns the code string or None."""
    url = f"https://asil.kr/asil/include/apt_li.jsp?code={region_cd}"
    body = curl_get_bytes(url).decode("euc-kr", errors="ignore")
    for m in re.finditer(r"searchApt\(this,\s*(\d+),\s*\\?'([^'\\]+)", body):
        if complex_name in m.group(2):
            return m.group(1)
    return None


def asil_fetch(asil_code, max_total=100):
    """Pull current listings for one complex from asil's JSON API. One request
    per trade group (매매/전세/월세) merged into the pipeline's row format."""
    rows = []
    for dealmode in ("A01", "B01", "B02,B03"):
        ts = str(int(time.time() * 1000))
        params = (
            f"asil_bldcode={asil_code}&focus_bldcode={asil_code}&oidx=1&oby=down"
            f"&total={max_total}&dealmode={dealmode}&dong=&user=&ptp_no="
            f"&asil_preminum={ASIL_PREMINUM}&asil_focus=&last_mm_num=0&{ts}"
        )
        url = f"https://realty.asil.kr/api_asil/data_sale_of_apt.aspx?{params}"
        body = curl_get(url, extra_headers=["Referer: https://asil.kr/"])
        try:
            items = json.loads(body).get("list_result") or []
        except (json.JSONDecodeError, TypeError, AttributeError):
            items = []
        for it in items:
            trade = it.get("DEALTYPE_NM")
            try:
                supply = float(it.get("SPLY_SPC") or 0)
                exclusive = float(it.get("EXCLS_SPC") or 0)
            except (TypeError, ValueError):
                continue
            if trade == "매매":
                price1 = str(it.get("DEAL_AMT", "")).replace(",", "")
                price2 = None
            elif trade == "전세":
                price1 = str(it.get("WRRNT_AMT", "")).replace(",", "")
                price2 = None
            else:  # 월세/단기 - 보증금 + 월차임
                price1 = str(it.get("WRRNT_AMT", "")).replace(",", "")
                lease = str(it.get("LEASE_AMT", "")).replace(",", "")
                price2 = lease or None
            dong = (it.get("BDONG_NM") or "").strip()
            if dong and not dong.endswith("동"):
                dong += "동"
            # 현재 층은 CORES_FLR_CNT_NM (FLR_DP_MTHD_CD=1 이면 숫자, 2 이면 저/중/고 글자).
            # 예전 이름 CORES_FLR_CNT 는 응답에 없어서 전 건이 "/51"처럼 비어 있었다.
            floor = _floor_label(it.get("CORES_FLR_CNT_NM", it.get("CORES_FLR_CNT", "")),
                                 it.get("TOT_FLR_CNT", ""))
            # SVC_DATE_STRT is "2026-08-22" -> normalize to "26.08.22" like the others
            d = (it.get("SVC_DATE_STRT") or "").replace("-", ".")
            date = d[2:] if len(d) == 10 else d
            rows.append({
                "source": "asil", "trade": trade, "dong": dong, "floor": floor,
                "supply": supply, "exclusive": exclusive,
                "price1": price1, "price2": price2,
                "date": date, "note": (it.get("FETR_DESC") or "").strip(),
            })
        time.sleep(0.3)
    return rows


# ---------------------------------------------------------------------------
# 부동산써브 (serve.co.kr) - another Naver mirror, COMPLEMENTARY to asil: each
# covers a different agent set (e.g. serve has 태영타운 전세/월세 that asil's
# partner-network misses; asil has complexes serve doesn't index at all). Union
# both for the fullest picture. Reverse-engineered (see NOTES):
#   - Vue SPA; API at www.serve.co.kr/<module>/v1/... , needs browser-ish headers
#     (Sec-Fetch-*) + a serveUuid cookie or the gateway returns MW_E096.
#   - listings:   /good/v1/map/getAtclList?tabNo=1&ldongCd=<법정동>&pageNum=N&offset=100
#                 (paginate all of a 법정동; each row carries aptNo/aptNm/price)
#   - complex map:/good/v1/map/getCmplxInfo?ldongCd=<법정동>  (aptNo <-> aptNm + counts)
# ---------------------------------------------------------------------------

SERVE_HEADERS = [
    "-H", "Referer: https://www.serve.co.kr/good/map?m=1",
    "-H", "Sec-Fetch-Site: same-origin", "-H", "Sec-Fetch-Mode: cors",
    "-H", "Sec-Fetch-Dest: empty", "-H", "Accept: application/json, text/plain, */*",
]


def _serve_get(url):
    uid = str(uuid.uuid4())
    cmd = ["curl", "-s", "-A", UA, *CURL_TIMEOUT_ARGS, "-b", f"serveUuid={uid}",
           *SERVE_HEADERS, url]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=SUBPROCESS_TIMEOUT).stdout
        return json.loads(out).get("data") or {}
    except (subprocess.TimeoutExpired, json.JSONDecodeError, TypeError, AttributeError):
        return {}


def _serve_amt_manwon(v):
    try:
        return str(int(str(v).replace(",", "")))
    except (TypeError, ValueError):
        return ""


def serve_fetch_ldong(ldong_cd, max_articles=3000):
    """Pull every 전세/월세/매매 listing in one 법정동 from serve, grouped by the
    complex's serve aptNo. Returns {aptNo: [rows]} in the pipeline's row shape."""
    base = "https://www.serve.co.kr/good/v1/map/getAtclList"
    common = f"?tabNo=1&ldongCd={ldong_cd}&cuid=&orderCd=1"
    total = _serve_get(f"{base}{common}&pageNum=0&offset=1").get("total", 0)
    by_apt = {}
    for pn in range(0, min(total, max_articles) + 1, 100):
        items = _serve_get(f"{base}{common}&pageNum={pn}&offset=100").get("resultList") or []
        if not items:
            break
        for it in items:
            trade = it.get("dealKindCdNm")
            if trade not in ("매매", "전세", "월세"):
                continue
            try:
                supply = float(it.get("suplyArea") or 0)
                exclusive = float(it.get("exusArea") or 0)
            except (TypeError, ValueError):
                continue
            price1 = _serve_amt_manwon(it.get("bscTnthWuntAmt"))
            price2 = _serve_amt_manwon(it.get("addTnthWuntAmt")) if trade == "월세" else None
            dong = str(it.get("dongNm") or "").strip()
            if dong and not dong.endswith("동"):
                dong += "동"
            floor = _floor_label(it.get("flr1", ""), it.get("flr2", "")).strip("/")
            d = (it.get("atclRegDttm") or "")[:10].replace("-", ".")  # 2026-08-22 -> 2026.08.22
            date = d[2:] if len(d) == 10 else d
            note = (it.get("dtlDesc") or it.get("atclSfeCn") or it.get("mvnInfoCn") or "").strip()
            by_apt.setdefault(str(it.get("aptNo")), []).append({
                "source": "serve", "trade": trade, "dong": dong, "floor": floor,
                "supply": supply, "exclusive": exclusive,
                "price1": price1, "price2": price2, "date": date, "note": note,
            })
        time.sleep(0.2)
    return by_apt


# ---------------------------------------------------------------------------
# Merge + report
# ---------------------------------------------------------------------------

def dedupe_by_unit(rows):
    """Collapse re-confirmations of the same physical unit (same source only -
    cross-source identity isn't attempted since IDs/floor labels differ)."""
    uniq = {}
    for r in rows:
        key = (r["source"], r["dong"], r.get("floor"), r["trade"], r.get("price1") or r.get("amt_sell"),
               r.get("price2") or r.get("amt_guar"))
        if key not in uniq or (r.get("date", "") > uniq[key].get("date", "")):
            uniq[key] = r
    return list(uniq.values())


_FLOOR_BAND = {"저층": "저", "중층": "중", "고층": "고"}


def _floor_label(cur, total):
    """'현재층/총층' 표기. 현재층이 저층·중층·고층 글자면 '저'·'중'·'고'로 통일하고
    ('층' 글자 없음), 숫자·빈 값은 그대로 둔다(빈 값이면 '/51')."""
    cur = str(cur or "").strip()
    return f"{_FLOOR_BAND.get(cur, cur)}/{total}"


def _floor_num(floor):
    """First (actual) floor number from labels like '46/51' or '중층/15층';
    non-numeric labels (고층/중층/저층) are kept as-is so they don't all collapse."""
    head = str(floor or "").split("/")[0]
    m = re.search(r"\d+", head)
    return m.group(0) if m else head.strip()


def _dong_norm(dong):
    """Normalize a 동 label so it matches across sources: 'A동'/'a동'->'A',
    '1102동'->'1102', '802'->'802'. Blank stays blank."""
    return str(dong or "").replace("동", "").strip().upper()


def dedupe_cross_source(rows):
    """Collapse the SAME physical unit that shows up on more than one source
    (asil aggregates Naver, which overlaps NEONET/Tencomz heavily, so a raw
    merge would double/triple-count). Keyed on trade + 전용면적 + 동 + actual floor
    + price. 동 is included on purpose: in big complexes the same 면적/층/가격 can
    exist in several 동, and dropping 동 wrongly collapses them into one (e.g.
    목동11단지 66㎡ 11층 21억 exists in 1102/1104/1106동). Source/id/dong-suffix
    are normalized away. Prefers the newest 확인 date, then a non-empty note."""
    def _better(a, b):
        return (a.get("date", "") > b.get("date", "")) or (
            a.get("date", "") == b.get("date", "")
            and len(a.get("note") or "") > len(b.get("note") or ""))

    # Pass 1: strong exact key (both sides have a real floor and matching area).
    uniq = {}
    order = []
    for r in rows:
        key = (r["trade"], round(float(r.get("exclusive") or 0), 1),
               _dong_norm(r.get("dong")),
               _floor_num(r.get("floor")), r.get("price1"), r.get("price2"))
        if key not in uniq:
            uniq[key] = r
            order.append(key)
        elif _better(r, uniq[key]):
            uniq[key] = r
    kept = [uniq[k] for k in order]

    # Pass 2: absorb a floor-less row (no numeric floor: blank, None, or a 저/중/고
    # band label) into an already-kept twin that has a real floor. Hanbang often
    # omits BOTH floor and 동, and reports the "type" 전용면적 (84.0 where asil has
    # the precise 84.96), so pass 1 can't match it. Since dedup runs per-complex,
    # a floor-less row matching an existing row on 거래+가격 with area within 2㎡ is
    # the same unit cross-listed; drop it. 동 is only enforced when BOTH rows have
    # one. Floor-bearing rows are added first so floor-less ones can find them.
    def _floorless(r):
        # 실층 숫자가 없는 행(빈 값·None·저/중/고 글자)은 소스와 무관하게
        # 같은 매물의 실층 숫자 행에 흡수되어, 표에는 실층 숫자가 남는다.
        return not _floor_num(r.get("floor")).isdigit()

    def _area(r):
        return float(r.get("exclusive") or 0)

    from collections import defaultdict
    kept.sort(key=_floorless)  # floor-bearing rows first
    idx = defaultdict(list)    # (trade,price1,price2) -> kept rows
    final = []
    for r in kept:
        if _floorless(r):
            k = (r["trade"], r.get("price1"), r.get("price2"))
            rdong = _dong_norm(r.get("dong"))
            twin = None
            for o in idx.get(k, []):
                if abs(_area(o) - _area(r)) > 2.0:
                    continue
                odong = _dong_norm(o.get("dong"))
                if rdong and odong and rdong != odong:
                    continue
                twin = o
                break
            if twin is not None:
                if not (twin.get("note") or "") and r.get("note"):
                    twin["note"] = r["note"]
                continue
        final.append(r)
        idx[(r["trade"], r.get("price1"), r.get("price2"))].append(r)
    return final


def to_pyeong(m2):
    return round(m2 / PYEONG, 1)


def krw(manwon_str):
    try:
        v = float(str(manwon_str).replace(",", ""))
    except (TypeError, ValueError):
        return "-"
    return f"{v/10000:.1f}억".replace(".0억", "억")


def print_report(complex_name, neonet_rows, tencomz_rows, hanbang_rows):
    print(f"\n{'='*70}\n{complex_name} - 매물 종합 리포트\n{'='*70}")

    combined = []
    for r in dedupe_by_unit(neonet_rows) + dedupe_by_unit(tencomz_rows):
        combined.append({
            "source": r["source"], "trade": r["trade"], "dong": r["dong"], "floor": r.get("floor", ""),
            "supply": r["supply"], "exclusive": r["exclusive"],
            "price1": r["price1"], "price2": r.get("price2"),
            "date": r.get("date", ""), "note": r.get("note", ""),
        })

    by_trade = {}
    for r in combined:
        by_trade.setdefault(r["trade"], []).append(r)

    for t in ["매매", "전세", "월세"]:
        lst = sorted(by_trade.get(t, []), key=lambda r: -r["supply"])
        print(f"\n--- {t} ({len(lst)}건, 네오넷+텐컴즈, 동일매물 동/층/가격 기준 중복제거) ---")
        for r in lst:
            py = to_pyeong(r["supply"])
            price = krw(r["price1"]) if not r["price2"] else f"보증금{krw(r['price1'])}/월{r['price2']}만"
            floor_disp = r['floor'] if ('층' in r['floor'] or not r['floor']) else f"{r['floor']}층"
            print(f"[{r['source']:7}] {py}평(전용{r['exclusive']}㎡) {r['dong']} {floor_disp} "
                  f"{price} 확인{r['date']} | {r['note']}")

    hb = dedupe_by_unit(hanbang_rows)
    print(f"\n--- 한방 교차검증 참고 ({len(hb)}건) ---")
    for r in hb:
        price = krw(r["amt_sell"]) if r["trade"] == "매매" else (
            krw(r["amt_guar"]) if r["trade"] == "전세" else f"보증금{krw(r['amt_guar'])}/월{r['amt_month']}만"
        )
        jm = r.get("jun_meter")
        excl = f"전용{jm}㎡" if jm and float(jm) > 0 else f"전용{r.get('jun_pyung','-')}평"
        print(f"{r['trade']} {r['dong']} {r['floor']}층 {r['gong_pyung']}평(공급)/{excl} {price} "
              f"확인{r['date']} {r['company']} | {r['note']}")


def print_region_report(region_cd, rletype, rows):
    print(f"\n{'='*70}\n지역코드 {region_cd} / {rletype} - 매물 리포트 (텐컴즈, 지역 필터가 아파트만큼\n엄격하지 않으니 결과 중 일부는 인접/다른 지역일 수 있음)\n{'='*70}")
    uniq = dedupe_by_unit(rows)
    by_trade = {}
    for r in uniq:
        by_trade.setdefault(r["trade"], []).append(r)
    for t in ["매매", "전세", "월세"]:
        lst = sorted(by_trade.get(t, []), key=lambda r: -r["supply"])
        print(f"\n--- {t} ({len(lst)}건) ---")
        for r in lst:
            py = to_pyeong(r["supply"])
            price = krw(r["price1"]) if not r["price2"] else f"보증금{krw(r['price1'])}/월{r['price2']}만"
            print(f"{r.get('name','') or '(건물명 미상)'} | {py}평(전용{r['exclusive']}㎡) {r['dong']} "
                  f"{r['floor']}층 {price} 확인{r['date']} | {r['note']}")


def run_region(region_cd, rletype, save_json=None):
    rows = tencomz_fetch_region(region_cd, rletype)
    print_region_report(region_cd, rletype, rows)
    if save_json:
        with open(save_json, "w", encoding="utf-8") as f:
            json.dump({"region_cd": region_cd, "rletype": rletype, "tencomz": rows}, f,
                       ensure_ascii=False, indent=2)
        print(f"\n(raw data saved to {save_json})")


def run(complex_name, region_cd=None, use_hanbang=True, save_json=None):
    cached = COMPLEX_CACHE.get(complex_name, {})
    region_cd = region_cd or cached.get("region_cd")

    neonet_cc = cached.get("neonet_complex_cd")
    if not neonet_cc:
        r, neonet_cc = neonet_resolve(complex_name)
        region_cd = region_cd or r
        print(f"[neonet] resolved region_cd={region_cd} complex_cd={neonet_cc}")

    if not region_cd:
        print("ERROR: no region_cd (법정동코드) known or resolved for this complex. "
              "Pass --region explicitly.", file=sys.stderr)
        sys.exit(1)

    tencomz_aptno = cached.get("tencomz_aptno")
    if not tencomz_aptno:
        tencomz_aptno, matched_label = tencomz_resolve_aptno(region_cd, complex_name)
        note = f" (matched label: {matched_label})" if matched_label and matched_label != complex_name else ""
        print(f"[tencomz] resolved aptNo={tencomz_aptno}{note}")

    neonet_rows = neonet_fetch(region_cd, neonet_cc) if neonet_cc else []
    tencomz_rows = tencomz_fetch(region_cd, tencomz_aptno) if tencomz_aptno else []
    hanbang_rows = hanbang_fetch(complex_name) if use_hanbang else []

    print_report(complex_name, neonet_rows, tencomz_rows, hanbang_rows)

    if save_json:
        with open(save_json, "w", encoding="utf-8") as f:
            json.dump({
                "complex": complex_name, "region_cd": region_cd,
                "neonet": neonet_rows, "tencomz": tencomz_rows, "hanbang": hanbang_rows,
            }, f, ensure_ascii=False, indent=2)
        print(f"\n(raw data saved to {save_json})")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("complex_name", nargs="?",
                     help='e.g. "목동신시가지13단지" (must match the official complex name). '
                          'Omit when using --region-only.')
    ap.add_argument("--region", help="10-digit 법정동코드 (region_cd/cortarNo). Optional if cached "
                                      "(named-complex mode) / looked up from REGION_CACHE by name isn't "
                                      "automatic - pass the code directly.")
    ap.add_argument("--region-only", action="store_true",
                     help="Region-wide mode for property types with no named complex "
                          "(빌라/다세대→--type 주택, 원룸, 상가, 등). Requires --region and --type.")
    ap.add_argument("--type", default="아파트", choices=TENCOMZ_TYPES,
                     help="Tencomz property type (--region-only mode only). Default: 아파트")
    ap.add_argument("--no-hanbang", action="store_true", help="skip Hanbang cross-check call")
    ap.add_argument("--json", help="also dump raw merged data to this JSON file")
    args = ap.parse_args()

    if args.region_only:
        if not args.region:
            print("ERROR: --region-only requires --region <법정동코드>", file=sys.stderr)
            sys.exit(1)
        run_region(args.region, args.type, save_json=args.json)
    else:
        if not args.complex_name:
            print("ERROR: complex_name is required unless --region-only is set", file=sys.stderr)
            sys.exit(1)
        run(args.complex_name, region_cd=args.region, use_hanbang=not args.no_hanbang, save_json=args.json)
