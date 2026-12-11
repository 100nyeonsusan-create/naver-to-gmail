"""그라소 견적서(스캔 PDF) -> 견적 묶음(공급범위~대금지불조건) 별 POR·품명·수량/중량·납기.

OCR 엔진: GitHub(리눅스)에서는 tesseract(kor+eng), 이 PC 시험용으로는 winocr.
확실하지 않으면(개수가 안 맞음 등) ok=False 로 돌려서 시트에 넣지 않게 함.
"""
import re
import datetime as dt

POR_RE = re.compile(r'(8\d{3})\s*[-_—–~]\s*([A-Z0-9]{3})\s*[-_—–~]\s*([A-Z0-9]{1,2})(?![A-Z0-9])')
# 수량/중량: "16.00 / 47.04" 또는 EasyOCR 가 칸을 나눠 읽은 "16.00\n47.04", "8.00\n,00", "8.00 /.00"
QW_RE = re.compile(r'(?<![\d.,])(\d+\.\d{2})\s*(?:[/|]\s*)?(?:\n\s*[/|]?\s*)?([.,]\d{1,3}|\d+[.,]\d{1,3}|\d{2}(?=\s*\n))(?![\d])')
YM_RE = re.compile(r'(20\d\d)\s*년\s*(\d{1,2})\s*월')
DD_RE = re.compile(r'(?<!\d)(\d{1,2})\s*[일잏읾]\s*[(（]\s*([월화수목금토일]?)')
NAME_RE = re.compile(r"[A-Z][A-Z0-9&./'\-]*(?:[ ]+(?:[A-Z][A-Z0-9&./'\-]*|\([A-Z0-9 .\-]+\)))*")
UNITS = {"EA", "ST", "SH", "RL", "SET", "KG", "M", "PC"}
FIX = [("니FTING", "LIFTING"), ("卜", "F"), ("—", "-"), ("–", "-")]


def _clean(t):
    for a, b in FIX:
        t = t.replace(a, b)
    return t


def ocr_pages(pdf_bytes, engine="tesseract", scale=2.0, top=0.5, psm=11):
    """각 페이지 위쪽(top 비율)만 OCR 한 글자 목록."""
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(pdf_bytes)
    out = []
    if engine == "winocr":
        import asyncio, winocr

        async def go():
            for i in range(len(doc)):
                img = doc[i].render(scale=scale).to_pil()
                w, h = img.size
                out.append((await winocr.recognize_pil(img.crop((0, 0, w, int(h * top))), "ko")).text)
        asyncio.run(go())
    elif engine == "hybrid":
        # 1) tesseract(빠름)로 '공급범위' 쪽만 찾고 2) 그 쪽과 다음 쪽만 EasyOCR(한글 날짜·표 정확)
        import pytesseract
        heads = []
        for i in range(len(doc)):
            img = doc[i].render(scale=1.5).to_pil().convert("L")
            w, h = img.size
            t = pytesseract.image_to_string(img.crop((0, 0, w, int(h * 0.3))), lang="kor+eng", config="--psm 11")
            if re.search(r'공\s*급\s*범\s*위|POR\s*N[O0]', t):
                heads.append(i)
        want = sorted(set(heads + [i + 1 for i in heads if i + 1 < len(doc)]))
        out = [""] * len(doc)
        for i in want:
            out[i] = easy_text(doc[i].render(scale=scale).to_pil(), top)
    else:
        import pytesseract
        for i in range(len(doc)):
            img = doc[i].render(scale=scale).to_pil().convert("L")
            w, h = img.size
            out.append(pytesseract.image_to_string(img.crop((0, 0, w, int(h * top))), lang="kor+eng", config="--psm %d" % psm))
    return out


_READER = None


def easy_text(img, top=0.5):
    """EasyOCR 결과를 줄(위→아래)·칸(왼→오른) 순서로 한 줄에 하나씩."""
    global _READER
    import numpy as np
    if _READER is None:
        import easyocr
        _READER = easyocr.Reader(["ko", "en"], gpu=False, verbose=False)
    w, h = img.size
    res = _READER.readtext(np.array(img.crop((0, 0, w, int(h * top))).convert("RGB")), detail=1, paragraph=False)
    res.sort(key=lambda x: (round(x[0][0][1] / 15), x[0][0][0]))
    return "\n".join(x[1] for x in res)


def groups_from_pages(pages):
    """공급범위가 있는 쪽부터 '대금지불'이 나올 때까지(다음 쪽으로 이어지면 이어 붙임)를 한 묶음으로."""
    groups, i = [], 0
    while i < len(pages):
        t = _clean(pages[i])
        m = re.search(r'공\s*급\s*범\s*위', t)
        if not m:
            i += 1
            continue
        seg = t[m.end():]
        whole = t
        j = i
        while not re.search(r'수\s*출\s*용|인\s*도\s*조\s*건', seg) and j + 1 < len(pages) and j - i < 2:
            j += 1
            nxt = _clean(pages[j])
            if re.search(r'공\s*급\s*범\s*위', nxt):
                break
            seg += "\n" + nxt
            whole += "\n" + nxt
        seg = re.split(r'수\s*출\s*용|인\s*도\s*조\s*건|선\s*급\s*금', seg)[0]
        groups.append(parse_group(seg, whole))
        i = j + 1
    return groups


def parse_group(seg, whole=""):
    pors, seen = [], set()
    for m in POR_RE.finditer(seg):
        k = (m.group(1), m.group(2), m.group(3).replace('O', '0') if re.fullmatch(r'[0-9OI]{1,2}', m.group(3)) else m.group(3))
        if k in seen:
            continue
        seen.add(k)
        seq = k[2]
        if re.fullmatch(r'[0-9OoIl]{1,2}', seq):  # OCR 이 0/1 을 O/I 로 읽는 경우
            seq = seq.replace('O', '0').replace('o', '0').replace('I', '1').replace('l', '1')
        pors.append({"ship": k[0], "por": k[1], "seq": seq, "at": m.start(), "end": m.end()})
    for n, r in enumerate(pors):
        nx = pors[n + 1]["at"] if n + 1 < len(pors) else len(seg)
        name = ""
        for mm in NAME_RE.finditer(seg[r["end"]:nx]):
            toks = mm.group(0).strip(" -.,").split()
            while toks and (len(re.findall(r'\d', toks[0])) >= 3 or toks[0] in UNITS):
                toks.pop(0)  # 자재번호 조각·단위가 앞에 붙은 경우
            s = " ".join(toks)
            if s in UNITS or re.search(r'\d{5,}', s) or len(s) < 3 or not re.search(r'[A-Z]{3}', s):
                continue
            name = s
            break
        r["name"] = re.sub(r'\s+', ' ', name)
    def _w(b):
        b = b.replace(",", ".")
        return float(b) if "." in b else float("0." + b)
    qw = [(float(a), _w(b)) for a, b in QW_RE.findall(seg)]
    ym = [(int(a), int(b)) for a, b in YM_RE.findall(seg)]
    dd = [(int(x), wd) for x, wd in DD_RE.findall(seg)]
    dates = []
    for k in range(min(len(ym), len(dd))):
        try:
            d0 = dt.date(ym[k][0], ym[k][1], dd[k][0])
            # 날짜 옆 요일 글자와 실제 요일이 다르면 숫자를 잘못 읽은 것 -> 확실하지 않음
            if not dd[k][1] or "월화수목금토일"[d0.weekday()] != dd[k][1]:
                d0 = None
            dates.append(d0)
        except ValueError:
            dates.append(None)
    n = len(pors)
    ok = n > 0 and len(qw) == n and len(ym) == len(dd) and None not in dates and \
        (len(dates) == n or (len(dates) >= 1 and len(set(dates)) == 1))
    items = []
    for k, r in enumerate(pors):
        q, w = (qw[k] if k < len(qw) else (None, None))
        due = dates[k] if len(dates) == n else (dates[0] if dates else None)
        if not r["name"] or not q or due is None:
            ok = False
        if q and abs(q - round(q)) > 1e-6:
            ok = False
        items.append({"ship": r["ship"], "por": r["por"], "seq": r["seq"], "name": r["name"],
                      "qty": q, "wt": w, "uw": (round(w / q, 3) if q and w is not None else None),
                      "due": due.isoformat() if due else None})
    return {"ok": ok, "items": items, "dates": [d.isoformat() for d in dates if d],
            "urgent_word": bool(re.search(r'긴\s*급', seg)), "super": bool(re.search(r'초\s*긴\s*급', whole[:6000])),
            "why": "POR %d개 / 수량·중량 %d개 / 납기 %d개" % (n, len(qw), len(dates))}


def decide(groups, mail_date, days=7):
    """급한 묶음(가장 빠른 납기가 메일 날짜+days 이내 또는 '긴급')만 골라 넣을 줄 / 넘어간 이유."""
    rows, notes = [], []
    for g in groups:
        ds = [dt.date.fromisoformat(x) for x in g["dates"]]
        first = min(ds) if ds else None
        urgent = g["urgent_word"] or (first is not None and (first - mail_date).days <= days)
        label = ",".join("%s-%s-%s" % (r["ship"], r["por"], r["seq"]) for r in g["items"][:3]) + \
            (" 외 %d개" % (len(g["items"]) - 3) if len(g["items"]) > 3 else "")
        if not urgent:
            notes.append("%s 납기 %s - 급하지 않음" % (label, first or "?"))
            continue
        if not g["ok"]:
            notes.append("(애매해서 넘어감) %s 급한 견적(납기 %s)인데 글자를 확실히 못 읽음(%s)" % (label, first or "?", g["why"]))
            continue
        for r in g["items"]:
            # 납기가 이미 지난 긴급 견적도 넣음(2026-12-11 사용자 결정, 예: 12/10 메일의 12/04 납기).
            # 날짜는 요일 글자 검사를 통과한 것만 오므로 60일 전까지는 실제 날짜로 봄.
            if r["due"] and not (-60 <= (dt.date.fromisoformat(r["due"]) - mail_date).days <= 400):
                notes.append("(애매해서 넘어감) %s 납기 이상(%s)" % (label, r["due"]))
                break
        else:
            for r in g["items"]:
                rows.append(dict(r, super=g["super"]))
    return rows, notes
