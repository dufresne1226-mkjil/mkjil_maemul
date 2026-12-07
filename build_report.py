#!/usr/bin/env python3
"""
Rebuild docs/index.html (the GitHub Pages report) from fresh listing data.

Sources: NEONET + 텐컴즈 + asil + 부동산써브(serve), cross-source-deduped.
serve blocks GitHub Actions' datacenter IP, so full 4-source builds run from
the always-on local machine's cron (refresh_all.sh); the daily workflow only
deploys the committed docs/. Run there, or manually from a serve-reachable IP.

Reads webapp/report.html as the template (keeps its CSS/JS and the older six
complexes' coverage-data; COMPLEX_INFO complexes get a computed coverage banner
and an info strip), refetches all COMPLEXES via pipeline.py's own functions, and
writes the merged result to docs/index.html for GitHub Pages to serve.
"""
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from pipeline import (
    COMPLEX_CACHE, PYEONG, neonet_fetch, tencomz_fetch, asil_fetch, asil_resolve_code,
    serve_fetch_ldong, dedupe_by_unit, dedupe_cross_source, to_pyeong,
)

REPO_ROOT = Path(__file__).parent
TEMPLATE = REPO_ROOT / "webapp" / "report.html"
OUTPUT = REPO_ROOT / "docs" / "index.html"

# 4번째 소스: 부동산써브(serve). serve는 법정동 단위로만 페이징되므로 해당 법정동을
# 한 번만 통째로 긁어 aptNo로 필터한다. 값: 표시명 -> (법정동, serve aptNo).
# serve가 인덱싱하지 않는 단지(예: 목동12단지)는 생략 -> serve 기여 0.
# NB: serve는 GitHub Actions 데이터센터 IP를 차단한다. GH에서 돌면 빈손이 되어
# 자연히 3소스로 축소되고, serve가 통하는 로컬(크론)에서 돌 때만 4소스가 된다.
SERVE_APT = {
    "목동신시가지11단지": ("1147010100", "22959"),
    "목동신시가지13단지": ("1147010100", "438"),
    "목동힐스테이트":     ("1147010100", "108438"),
    "래미안목동아델리체":  ("1147010100", "121979"),
    "디큐브시티":        ("1153010100", "27310"),
    "신트리1단지":       ("1147010100", "672"),   # 신트리3단지·신정현대5차는 serve 미등록이라 생략
}
_serve_cache = {}  # 법정동 -> {aptNo: [rows]} (법정동당 1회만 fetch)


def serve_rows_for(name):
    """이 단지의 serve 매물 리스트. 법정동을 한 번만 긁어 캐시에서 재사용."""
    hit = SERVE_APT.get(name)
    if not hit:
        return []
    ldong, apt = hit
    if ldong not in _serve_cache:
        try:
            _serve_cache[ldong] = serve_fetch_ldong(ldong)
        except Exception as e:  # noqa: BLE001 - serve 실패는 3소스로 자연 축소
            print(f"  serve {ldong} fetch 실패({e}) - 이 법정동은 건너뜀", file=sys.stderr)
            _serve_cache[ldong] = {}
    return _serve_cache[ldong].get(apt, [])

# Display-name -> COMPLEX_CACHE key. Most match exactly; 디큐브시티 isn't
# cached (auto-resolves each time) so it's listed explicitly.
COMPLEXES = [
    "목동신시가지11단지",
    "목동신시가지12단지",
    "목동신시가지13단지",
    "디큐브시티",
    "목동힐스테이트",
    "래미안목동아델리체",
    "신트리1단지",
    "신트리3단지",
    "신정현대5차",
]


# 단지 정보(세대수·사용승인일·용적률·주차대수)와 타입별 공급면적(㎡). 출처는 당근부동산
# 단지 페이지(realty.daangn.com/complexes/<번호>)의 단지정보·면적정보, 2026-12-07 확인
# (목동신시가지11단지 10871799, 12단지 10871796, 13단지 10871778, 디큐브시티 10831834,
#  목동힐스테이트 10868063, 래미안목동아델리체 10867890, 신트리1단지 10871936,
#  신트리3단지 10871950, 신정현대5차 10871947).
# 바뀌지 않는 사실값이라 빌드마다 받지 않는다.
# "supply"(타입별 공급면적)가 있는 단지는 평형 배너를 매 빌드의 실제 매물로 계산하고,
# 없는 단지(기존 6개)는 템플릿의 정적 coverage-data(손으로 만든 값)를 그대로 쓴다.
# 용적률은 당근 표기값(현재 용적률)이다. 디큐브시티 주차 대수에는 상업시설분이 들어 있을 수 있다.
COMPLEX_INFO = {
    "목동신시가지11단지": {"households": 1595, "approved": "1988.10.03", "far": 120, "parking": 646},
    "목동신시가지12단지": {"households": 1860, "approved": "1988.10.06", "far": 119, "parking": 873},
    "목동신시가지13단지": {"households": 2280, "approved": "1987.07.30", "far": 159, "parking": 1625},
    "디큐브시티": {"households": 524, "approved": "2011.07.18", "far": 746, "parking": 2447},
    "목동힐스테이트": {"households": 1081, "approved": "2016.05.19", "far": 252, "parking": 1337},
    "래미안목동아델리체": {"households": 1497, "approved": "2021.01.28", "far": 257, "parking": 1957},
    "신트리1단지": {"households": 997, "approved": "1999.05.21", "far": 287, "parking": 566,
                  "supply": [68.51, 69.43, 69.64, 82.24, 82.85, 83.28]},
    "신트리3단지": {"households": 537, "approved": "2000.10.11", "far": 263, "parking": 625,
                  "supply": [109.87, 110.33, 110.59]},
    "신정현대5차": {"households": 361, "approved": "1999.11.30", "far": 281, "parking": 593,
                  "supply": [70.07, 89.37, 101.12, 105.99, 121.91, 135.49, 169.23]},
}


def coverage_for(name, rows):
    """명단의 평형 중 현재 매물이 있는 평형(ours)과 없는 평형(missing).
    평형 이름은 타입별 공급면적을 평으로 환산해 반올림한 값이다. 같은 평형의 타입이 여럿이어도
    (예: 신트리3단지 33평 3타입) 하나로 묶고, 매물 행의 평이 그 타입의 평과 0.3평 이내이면
    그 평형에 매물이 있는 것으로 본다."""
    by_label = {}
    for s in COMPLEX_INFO[name]["supply"]:
        by_label.setdefault(int(s / PYEONG + 0.5), []).append(s / PYEONG)
    have = {lab for lab, exact in by_label.items()
            if any(abs(r["pyeong"] - e) <= 0.3 for r in rows for e in exact)}
    roster = sorted(by_label)
    return {"ours": sorted(have), "roster": roster, "missing": [p for p in roster if p not in have]}


def info_for_page(name):
    i = COMPLEX_INFO[name]
    return {"households": i["households"], "approved": i["approved"], "far": i["far"],
            "parking": i["parking"], "parkPerHh": round(i["parking"] / i["households"], 1)}


def inject_json(html, script_id, obj):
    """<script id=script_id type="application/json">…</script> 내용을 obj 로 바꾼다(정확히 1개여야 함)."""
    pattern = re.compile(r'(<script id="%s" type="application/json">).*?(</script>)' % re.escape(script_id), re.DOTALL)
    html, n = pattern.subn(lambda m: m.group(1) + json.dumps(obj, ensure_ascii=False) + m.group(2), html)
    if n != 1:
        print(f"ERROR: expected exactly 1 {script_id} script tag, found {n}", file=sys.stderr)
        sys.exit(1)
    return html


def fetch_complex(name):
    cached = COMPLEX_CACHE.get(name, {})
    region_cd = cached.get("region_cd")
    neonet_cc = cached.get("neonet_complex_cd")
    tencomz_aptno = cached.get("tencomz_aptno")
    asil_code = cached.get("asil_code")

    if not neonet_cc or not region_cd:
        from pipeline import neonet_resolve
        r, neonet_cc = neonet_resolve(name)
        region_cd = region_cd or r
    if not tencomz_aptno:
        from pipeline import tencomz_resolve_aptno
        tencomz_aptno, _ = tencomz_resolve_aptno(region_cd, name)
    if not asil_code and region_cd:
        asil_code = asil_resolve_code(region_cd, name)

    neonet_rows = neonet_fetch(region_cd, neonet_cc) if neonet_cc else []
    tencomz_rows = tencomz_fetch(region_cd, tencomz_aptno) if tencomz_aptno else []
    asil_rows = asil_fetch(asil_code) if asil_code else []
    serve_rows = serve_rows_for(name)

    # dedupe within each source first, then across sources (asil aggregates
    # Naver, which overlaps NEONET/Tencomz heavily - a raw merge triple-counts).
    merged = (dedupe_by_unit(neonet_rows) + dedupe_by_unit(tencomz_rows)
              + dedupe_by_unit(asil_rows) + dedupe_by_unit(serve_rows))
    combined = []
    for r in dedupe_cross_source(merged):
        combined.append({
            "source": r["source"], "trade": r["trade"], "dong": r["dong"],
            "floor": r.get("floor", ""), "pyeong": to_pyeong(r["supply"]),
            "exclusive": r["exclusive"], "price1": r["price1"],
            "price2": r.get("price2"), "date": r.get("date", ""),
            "note": r.get("note", ""),
        })
    return combined


def main():
    data = {}
    for i, name in enumerate(COMPLEXES):
        if i > 0:
            # Light courtesy gap between complexes. The old 15s here was a
            # GitHub-Actions-IP anti-throttle mitigation (that runner IP got
            # bot-flagged); now the build runs on the always-on local machine,
            # whose IP fetches full results back-to-back with no throttling, so
            # the 15s was ~75s of dead wait per run. 1s is plenty of courtesy.
            time.sleep(1)
        rows = fetch_complex(name)
        data[name] = rows
        print(f"{name}: {len(rows)} rows", file=sys.stderr)

    total = sum(len(v) for v in data.values())
    if total == 0:
        print("ERROR: 0 rows across all complexes - likely a network/scrape "
              "failure, refusing to overwrite docs/index.html with empty data.",
              file=sys.stderr)
        sys.exit(1)

    html = TEMPLATE.read_text(encoding="utf-8")
    new_json = json.dumps(data, ensure_ascii=False)

    pattern = re.compile(
        r'(<script id="listing-data" type="application/json">).*?(</script>)',
        re.DOTALL,
    )
    html, n = pattern.subn(lambda m: m.group(1) + new_json + m.group(2), html)
    if n != 1:
        print(f"ERROR: expected exactly 1 listing-data script tag, found {n}",
              file=sys.stderr)
        sys.exit(1)

    # 단지 정보 줄과 평형 배너: COMPLEX_INFO 단지는 이번 빌드의 매물로 평형 배너를 계산하고,
    # 나머지 단지는 템플릿의 기존 coverage-data 를 그대로 둔다.
    coverage = json.loads(re.search(
        r'<script id="coverage-data" type="application/json">(.*?)</script>', html, re.DOTALL).group(1))
    for name, i in COMPLEX_INFO.items():
        if name in data and i.get("supply"):
            coverage[name] = coverage_for(name, data[name])
    html = inject_json(html, "coverage-data", coverage)
    html = inject_json(html, "complex-info", {n: info_for_page(n) for n in COMPLEX_INFO if n in data})

    OUTPUT.parent.mkdir(exist_ok=True)
    OUTPUT.write_text(html, encoding="utf-8")
    print(f"wrote {OUTPUT} ({len(html)} bytes, {total} total rows)", file=sys.stderr)


if __name__ == "__main__":
    main()
