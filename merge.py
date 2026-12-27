#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""EPG 소스들을 병합해 epg-kr-merged.xml 생성 (소스 하나가 죽거나 편성이 끊겨도 계속 진행)

소스
- A(kenpark76)    : 채널 id가 koreatv-final.m3u의 tvg-id와 그대로 맞는다. (원래 소스, 1순위)
- B(iptv-epg.org) : 채널 id가 달라서 채널 이름(정규화)으로 맞춘다.
- C(epgshare01)   : 채널 id가 달라서 채널 이름(정규화)으로 맞춘다.

채널마다 '지금/앞으로 편성'(stop >= now - 1h)이 남아 있는 소스를 고른다.
A가 신선하면 예전처럼 A를 먼저 쓰고, A에 그 채널의 앞으로 편성이 없으면 B → C 순서로 넘어간다.
이름으로 맞춘 소스의 편성은 <programme channel="..."> 속성을 M3U의 tvg-id로 바꿔 내보낸다.
"""
import re, html, gzip, time, urllib.request, unicodedata
from datetime import datetime, timezone, timedelta

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/112.0.0.0 Safari/537.36"}

SRC_A = "https://raw.githubusercontent.com/kenpark76/kenpark76.github.io/refs/heads/main/koreatvEPG.xml"   # kenpark76
SRC_B = "https://iptv-epg.org/files/epg-kr.xml"                                                             # iptv-epg.org
SRC_C = "https://epgshare01.online/epgshare01/epg_ripper_KR1.xml.gz"                                        # epgshare01 (KR1)
M3U   = "koreatv-final.m3u"   # 저장소 안 M3U 경로
OUT   = "epg-kr-merged.xml"   # 생성될 병합 EPG

# 우선순위 순서. 앞 소스에 그 채널의 앞으로 편성이 있으면 뒤 소스는 쓰지 않는다.
SOURCES = [
    ("A", "kenpark", SRC_A),
    ("B", "iptv-epg", SRC_B),
    ("C", "epgshare", SRC_C),
]

# 껍데기 편성. 이 제목은 '편성 있음'으로 세지 않는다.
NO_DATA = ("no data", "n/a")

# 실제 피드 채널 이름으로 확인한 한/영 표기 차이만 잇는다.
# (예: M3U 'KBS드라마' ↔ epgshare 'KBS Drama', M3U 'EBS+1' ↔ epgshare 'EBS플러스1')
ALIASES = {
    # KBS
    "kbs드라마": "kbsdrama", "kbs조이": "kbsjoy", "kbs키즈": "kbskids",
    "kbs라이프": "kbslife", "kbs스토리": "kbsstory",
    # SBS
    "sbs플러스": "sbsplus", "sbs퍼니": "sbsfune", "sbs골프": "sbsgolf",
    "sbs스포츠": "sbssports", "sbs라이프": "sbslife", "sbs비즈": "sbsbiz",
    "sbs골프2": "sbsgolf2",
    # MBC
    "mbc에브리원": "mbcevery1", "mbc엠": "mbcm", "mbc온": "mbcon", "mbc넷": "mbcnet",
    # 종편·보도
    "tv조선": "tvchosun", "tv조선2": "tvchosun2",
    "채널a": "channela", "채널a플러스": "channelaplus",
    "mbn플러스": "mbnplus", "연합뉴스tv": "yeonhapnewstv",
    # 케이블·기타
    "중화tv": "chunghwatv", "히스토리": "history", "투니버스": "tooniverse",
    "애니맥스": "animax", "애니박스": "anibox", "라이프타임": "lifetime",
    "아리랑tv": "arirangtv", "아리랑라디오": "arirangradio",
    "ebs플러스1": "ebsplus1", "ebs플러스2": "ebsplus2", "ebs1tv": "ebs",
    "cj온스타일": "cjonstyle", "cj온스타일플러스": "cjonstyleplus",
    "현대홈쇼핑": "hyundaihomeshopping", "현대홈쇼핑plusshop": "hyundaihomeshoppingplusshop",
    "롯데홈쇼핑": "lottehomeshopping", "롯데onetv": "lotteonetv",
    "w쇼핑": "wshopping", "쇼핑엔티": "shoppingnt", "공영쇼핑": "gongyounghomeshopping",
    "kbsworldtv": "kbsworld",
}


def fetch(url, required=True, tries=3):
    """3회 재시도. required=False 인 소스가 끝내 실패하면 빈 문자열을 돌려주고 계속 진행."""
    last = None
    for i in range(1, tries + 1):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=90) as r:
                data = r.read()
            if data[:2] == b"\x1f\x8b":
                data = gzip.decompress(data)
            return data.decode("utf-8", "replace")
        except Exception as e:
            last = e
            print(f"  [warn] {url} 실패 ({i}/{tries}): {e}")
            if i < tries:
                time.sleep(5 * i)
    if required:
        raise last
    print(f"  [warn] {url} 건너뜀 — 이 소스 없이 병합합니다")
    return ""


def parse_dt(s):
    try:
        return datetime.strptime(s.strip(), "%Y%m%d%H%M%S %z")
    except Exception:
        return None


def parse(xml):
    """returns chans {id: [display-name...]}, progs {id: [(start_dt, stop_dt, block), ...]}"""
    chans = {}
    for m in re.finditer(r'<channel\b[^>]*id="([^"]*)"[^>]*>(.*?)</channel>', xml, re.S):
        cid = html.unescape(m.group(1))
        dns = [html.unescape(x).strip() for x in re.findall(r"<display-name[^>]*>(.*?)</display-name>", m.group(2), re.S)]
        chans.setdefault(cid, [d for d in dns if d] or [cid])

    progs, skipped = {}, 0
    for m in re.finditer(r'<programme\b[^>]*>.*?</programme>', xml, re.S):
        block = m.group(0).strip()
        op = block[:block.index(">") + 1]          # <programme ...> 여는 태그만
        mc = re.search(r'\bchannel="([^"]*)"', op)
        if not mc:
            continue
        cid = html.unescape(mc.group(1))
        t = re.search(r'<title[^>]*>(.*?)</title>', block, re.S)
        title = html.unescape(t.group(1)).strip() if t else ""
        if title.lower() in NO_DATA:
            skipped += 1
            continue
        ms = re.search(r'\bstart="([^"]*)"', op)
        me = re.search(r'\bstop="([^"]*)"', op)
        progs.setdefault(cid, []).append((parse_dt(ms.group(1)) if ms else None,
                                          parse_dt(me.group(1)) if me else None,
                                          block))
    if skipped:
        print("  [parse] No Data 편성 %d건 제외" % skipped)
    return chans, progs


def norm_name(s):
    """채널 이름 비교용 키: 소문자, 공백/기호 제거, 'KR - '·'KP ' 접두어·괄호·HD 표기 제거, 한/영 표기 통일."""
    s = unicodedata.normalize("NFKC", s).lower().strip()
    s = re.sub(r"^(?:kr|kp)\s*-\s*", "", s)        # iptv-epg "KR - ..."
    s = re.sub(r"^kp\s+", "", s)                    # iptv-epg "KP ..."
    s = s.replace("+", " plus ")                     # EBS+1, CJ OnStyle+ → plus
    s = re.sub(r"\(.*?\)|（.*?）", "", s)             # (유료) 같은 꼬리표
    s = re.sub(r"\b(fhd|uhd|hd)\b", "", s)
    s = re.sub(r"[^0-9a-z가-힣]", "", s)
    return ALIASES.get(s, s)


def id_key(cid):
    """채널 id 자체를 이름 키로 (예: 'SBS.Biz.kr' → 'sbsbiz')."""
    c = cid[:-3] if cid.lower().endswith(".kr") else cid
    return norm_name(c)


def build_lookup(chans, progs):
    """정규화 이름/채널 id → 소스 채널 id. 같은 키가 여러 채널에 걸리면 모호하므로 뺀다."""
    tmp = {}
    for cid in set(chans) | set(progs):
        keys = {id_key(cid)}
        for d in chans.get(cid, []):
            keys.add(norm_name(d))
        for k in keys:
            if k:
                tmp.setdefault(k, set()).add(cid)
    return {k: next(iter(v)) for k, v in tmp.items() if len(v) == 1}


def esc(s):
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
             .replace('"', "&quot;").replace("'", "&apos;"))


def retarget(block, cid):
    """<programme ... channel="원래id" ...> 의 channel 속성만 M3U tvg-id로 바꾼다."""
    p = block.index(">") + 1
    op, rest = block[:p], block[p:]
    op = re.sub(r'(\bchannel=")[^"]*(")', lambda m: m.group(1) + esc(cid) + m.group(2), op, count=1)
    return op + rest


def upcoming_count(blocks, thr):
    """지금 또는 앞으로 편성: stop(없으면 start) >= thr (now - 1h)."""
    n = 0
    for start, stop, _ in blocks:
        ref = stop or start
        if ref is not None and ref >= thr:
            n += 1
    return n


def last_stop(blocks):
    refs = [stop or start for start, stop, _ in blocks if (stop or start) is not None]
    return max(refs) if refs else None


def main():
    now = datetime.now(timezone.utc)
    thr = now - timedelta(hours=1)
    kst = timezone(timedelta(hours=9))

    # M3U: tvg-id 순서대로, 채널 표시 이름은 EXTINF 줄 끝(',이름')
    m3u = open(M3U, encoding="utf-8").read()
    ids, names = [], {}
    for line in m3u.splitlines():
        if line.startswith("#EXTINF"):
            m = re.search(r'tvg-id="([^"]*)"', line)
            cid = html.unescape(m.group(1)) if m else ""
            if cid not in names:
                ids.append(cid)
                names[cid] = line.rsplit(",", 1)[-1].strip()
    ids = [i for i in ids if i]
    print("M3U 채널:", len(ids))
    print("지금 시각: %s (upcoming 기준: stop >= %s)" % (now.astimezone(kst).strftime("%Y-%m-%d %H:%M %z"),
                                                     thr.astimezone(kst).strftime("%Y-%m-%d %H:%M %z")))

    sources = []
    for label, tag, url in SOURCES:
        ch, pr = parse(fetch(url, required=False))
        up = sum(upcoming_count(b, thr) for b in pr.values())
        tot = sum(map(len, pr.values()))
        ls = max((last_stop(b) for b in pr.values() if last_stop(b)), default=None)
        print("%s(%s): channel %d / programme %d / upcoming %d%s" % (
            label, tag, len(ch), tot, up,
            (" / 마지막 편성 %s" % ls.astimezone(kst).strftime("%Y-%m-%d %H:%M %z")) if ls else ""))
        sources.append({"label": label, "tag": tag, "ch": ch, "pr": pr, "lookup": build_lookup(ch, pr)})

    # 모든 소스가 비었으면 기존 파일을 건드리지 않고 실패 (파이프라인에 알림)
    if not any(s["pr"] for s in sources):
        raise SystemExit("모든 EPG 소스 수집 실패 - 기존 %s 유지" % OUT)

    out_ch, out_pr, missing = [], [], []
    picked = {}   # label -> {"id": n, "name": n}
    out_upcoming = 0
    for cid in ids:
        name = names[cid]
        cands = []
        for si, s in enumerate(sources):
            key, how = None, None
            if cid in s["pr"]:
                key, how = cid, "id"
            else:
                hit = s["lookup"].get(norm_name(name))
                if hit and hit in s["pr"]:
                    key, how = hit, "name"
            if key:
                blocks = s["pr"][key]
                cands.append({"si": si, "s": s, "key": key, "how": how, "blocks": blocks,
                              "up": upcoming_count(blocks, thr)})
        if not cands:
            missing.append(cid)
            continue

        # 지금/앞으로 편성이 있는 소스가 있으면 그중 우선순위가 앞선 소스(A → B → C)를 쓴다.
        # (A가 신선하면 예전과 똑같이 A만 사용. A가 stale로 죽은 채널만 B → C로 넘어간다.)
        fresh = [c for c in cands if c["up"] > 0]
        if fresh:
            pick = fresh[0]
        else:
            # 어느 소스에도 앞으로 편성이 없으면 예전처럼 편성이 많은 소스(동률이면 우선순위)
            pick = max(cands, key=lambda c: (len(c["blocks"]), -c["si"]))

        s = pick["s"]
        if pick["how"] == "id":
            dns = s["ch"].get(pick["key"], [name])
        else:
            dns = [name]                      # 이름으로 맞춘 채널은 M3U 이름을 쓴다
        out_ch.append((cid, dns))

        blocks = pick["blocks"]
        if pick["how"] == "name":
            blocks_out = [retarget(b, cid) for _, _, b in blocks]
        else:
            blocks_out = [b for _, _, b in blocks]
        out_pr.extend(blocks_out)
        out_upcoming += pick["up"]

        st = picked.setdefault(s["label"], {"id": 0, "name": 0})
        st[pick["how"]] += 1

    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<tv generator-info-name="kenpark76 + iptv-epg.org + epgshare01 merged">']
    for cid, dns in out_ch:
        lines.append('  <channel id="%s">' % esc(cid))
        lines += ["    <display-name>%s</display-name>" % esc(d) for d in dns]
        lines.append("  </channel>")
    lines += ["  " + p for p in out_pr]
    lines.append("</tv>")
    xml_out = "\n".join(lines) + "\n"
    open(OUT, "w", encoding="utf-8").write(xml_out)

    print("병합 채널: %d | 편성 합계: %d | 앞으로 편성(stop >= now): %d" % (len(out_ch), len(out_pr), out_upcoming))
    print("소스별 채택: " + ", ".join("%s=%d(id %d/이름 %d)" % (lbl, v["id"] + v["name"], v["id"], v["name"])
                                          for lbl, v in sorted(picked.items(), key=lambda kv: "ABC".find(kv[0]))))
    print("편성 없는 id:", missing)


if __name__ == "__main__":
    main()
