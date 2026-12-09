"""다음 메일(모든 받은 메일 폴더) -> 지메일 받은편지함 복사. 다음 메일은 읽기 전용.

copy_mail.py(네이버용)는 받은메일함만 보지만, 다음 메일은 필터로 업체별 폴더에 바로 들어가므로
이 스크립트는 모든 폴더(보낸·임시·스팸·휴지통 등 제외)를 돌며 새 메일을 복사한다.
- 다음: EXAMINE(읽기 전용) + BODY.PEEK 만 사용(copy_mail.ReadOnlyIMAP 이 쓰기 명령 차단). 읽음 표시 안 바뀜.
- 지메일: 같은 Message-ID 가 이미 있으면 건너뜀(받는 곳 웹 앱 GAS_URL). 다음 폴더 이름을 라벨 "다음/<폴더>" 로 붙임.
- 환경 변수: DAUM_USER, DAUM_PASS, GAS_URL, SINCE_DATE(예: 07-Sep-2026) 또는 DAYS, LOOP_MINUTES, INTERVAL_SECONDS
"""
import os
import re
import sys
import time
import base64
from datetime import datetime, timedelta

import copy_mail as cm

HOST = "imap.daum.net"
# 받은 메일이 아닌 폴더(이름·특수 표시로 제외)
SKIP_FLAGS = ("\\Sent", "\\Drafts", "\\Trash", "\\Junk", "\\Noselect", "\\All", "\\Flagged")
SKIP_NAMES = ("보낸메일함", "내게쓴메일함", "임시보관함", "예약메일함", "스팸메일함", "스팸함", "휴지통",
              "Sent", "Drafts", "Trash", "Spam", "Junk", "보낸편지함", "임시보관", "수신확인",
              "예약편지함", "내게쓴편지함")


class LabelReceiver(cm.Receiver):
    """지메일에 넣을 때(또는 이미 있을 때) 다음 폴더 이름을 라벨 "다음/<폴더>" 로 붙임."""
    label = ""

    def has(self, mid):
        p = {"op": "has", "ids": [mid]}
        if self.label:
            p["label"] = self.label
        return bool(self._post(p)["has"][0])

    def put(self, raw, when):
        p = {"op": "put", "raw": base64.b64encode(raw).decode()}
        if self.label:
            p["label"] = self.label
        self._post(p)
        if is_quote(self.label, raw):
            QUOTES.append(raw)
        return True


QUOTES = []  # 이번에 지메일에 넣은 그라소 견적 메일(원본) -> 복사 뒤 OCR
QUOTE_SUBJ = re.compile(r"성하\s*(긴급)?\s*견적\s*\d+\s*건")


def is_quote(label, raw):
    if label == "그라소 견적":
        return True
    try:
        import email
        from email.header import decode_header, make_header
        msg = email.message_from_bytes(raw)
        return bool(QUOTE_SUBJ.search(str(make_header(decode_header(msg.get("Subject", ""))))))
    except Exception:
        return False


def quote_test(n, days):
    """(수동 실행 시험) 최근 days 일 '그라소 견적' 폴더 메일을 OCR 해서 시트에는 안 쓰고(dry) 결과만 Apps Script 에 남김."""
    for raw, name in list_folders(n):
        if name != "그라소 견적":
            continue
        n.select(q(raw), readonly=True)
        since = (datetime.now(cm.KST) - timedelta(days=days)).strftime("%d-%b-%Y")
        typ, data = n.uid("SEARCH", None, "SINCE", since)
        for uid in (data[0].split() if data and data[0] else []):
            typ, d = n.uid("FETCH", uid, "(BODY.PEEK[])")
            body = next((p[1] for p in d if isinstance(p, tuple)), None)
            if body:
                QUOTES.append(body)
        cm.log("견적 시험: %d통" % len(QUOTES))
        process_quotes(dry=True)


def process_quotes(dry=False):
    """견적서 PDF 를 전 페이지 OCR -> 급한 묶음만 철의장 시트 웹 앱(op=quote)으로 보냄. 공개 로그에는 개수만."""
    url = os.environ.get("DAUM_ORDER_URL", "").strip()
    tok = os.environ.get("DAUM_ORDER_TOKEN", "").strip()
    while QUOTES:
        raw = QUOTES.pop(0)
        try:
            import email, json, urllib.request
            from email.header import decode_header, make_header
            from email.utils import parsedate_to_datetime
            import quote_ocr
            msg = email.message_from_bytes(raw)
            mid = (msg.get("Message-ID") or "").strip()
            subj = str(make_header(decode_header(msg.get("Subject", ""))))
            try:
                mdate = parsedate_to_datetime(msg.get("Date")).astimezone(cm.KST).date()
            except Exception:
                mdate = datetime.now(cm.KST).date()
            pdfs = []
            for part in msg.walk():
                fn = part.get_filename()
                if fn:
                    fn = str(make_header(decode_header(fn)))
                if fn and fn.lower().endswith(".pdf"):
                    pdfs.append((fn, part.get_payload(decode=True)))
            for fn, data in pdfs:
                t0 = time.time()
                pages = quote_ocr.ocr_pages(data, "tesseract")[:150]
                groups = quote_ocr.groups_from_pages(pages)
                rows, notes = quote_ocr.decide(groups, mdate)
                cm.log("견적 OCR: %d쪽 / 묶음 %d / 넣을 줄 %d / %.0f초" % (len(pages), len(groups), len(rows), time.time() - t0))
                if url and tok:
                    body = {"token": tok, "op": "quote", "msgid": mid, "subject": subj, "file": fn,
                            "date": mdate.isoformat(), "rows": rows, "notes": notes, "dry": dry}
                    if dry:  # 시험 때만: OCR 글자 일부를 (공개 로그가 아닌) Apps Script 속성에 남겨 진단
                        body["why"] = ["psm11: " + g["why"] + (" ok" if g["ok"] else " X") for g in groups]
                        for psm in (4, 3, 12):
                            pg2 = quote_ocr.ocr_pages(data, "tesseract", psm=psm)[:150]
                            for g in quote_ocr.groups_from_pages(pg2):
                                body["why"].append("psm%d: %s%s" % (psm, g["why"], " ok" if g["ok"] else " X"))
                        body["sample"] = pages[0][:1500]
                    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
                    with urllib.request.urlopen(req, timeout=300) as r:
                        res = r.read().decode("utf-8", "replace")
                    cm.log("견적 시트 요청:", res[:60].replace("\n", " ") if res.startswith("{\"ok\"") else "완료")
        except Exception as e:
            cm.log("견적 처리 실패:", type(e).__name__, str(e)[:120])


def work_now():
    """근무 시간(사용자 결정): 한국 시간 평일(토·일·공휴일 제외) 08:00~19:59 에만 확인. 시간 밖에 온 메일은 다음 근무 시간 첫 확인 때 복사(최근 DAYS일 다시 봄)."""
    now = datetime.now(cm.KST)
    if now.weekday() >= 5 or not (8 <= now.hour < 20):
        return False
    try:
        import holidays
        if now.date() in holidays.KR():
            return False
    except Exception:
        pass
    return True


def ping_sheet():
    """새 메일을 넣었으면 철의장 시트 자동입력(Apps Script 웹 앱)을 바로 깨움. 비밀 토큰이 맞을 때만 처리됨."""
    url = os.environ.get("DAUM_ORDER_URL", "").strip()
    tok = os.environ.get("DAUM_ORDER_TOKEN", "").strip()
    if not url or not tok:
        return
    import json, urllib.request
    try:
        time.sleep(5)  # 지메일 검색에 잡힐 시간
        req = urllib.request.Request(url, data=json.dumps({"token": tok}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=300) as r:
            r.read()
        cm.log("철의장 시트 자동입력 요청 완료")
    except Exception as e:
        cm.log("철의장 시트 요청 실패:", type(e).__name__, str(e)[:100])


def utf7_decode(s):
    """IMAP 수정 UTF-7 폴더 이름 -> 보통 글자."""
    def dec(m):
        t = m.group(1)
        if t == "":
            return "&"
        t = t.replace(",", "/")
        t += "=" * (-len(t) % 4)
        return base64.b64decode(t).decode("utf-16-be")
    return re.sub(r"&([^-]*)-", dec, s)


def list_folders(n):
    typ, data = n.list()
    out = []
    for line in data or []:
        s = line.decode("utf-8", "replace") if isinstance(line, bytes) else str(line)
        m = re.match(r'\((?P<flags>[^)]*)\)\s+(?P<sep>"[^"]*"|NIL)\s+(?P<name>.+)$', s)
        if not m:
            continue
        flags = m.group("flags")
        raw = m.group("name").strip()
        if raw.startswith('"') and raw.endswith('"'):
            raw = raw[1:-1]
        name = utf7_decode(raw)
        if any(f.lower() in flags.lower() for f in SKIP_FLAGS):
            continue
        if any(name == k or name.endswith("/" + k) for k in SKIP_NAMES):
            continue
        out.append((raw, name))
    return out


def q(raw):
    return '"%s"' % raw.replace("\\", "\\\\").replace('"', '\\"')


def uidnext(n, raw):
    typ, d = n.status(q(raw), "(UIDNEXT)")
    if typ != "OK" or not d or not d[0]:
        return None
    m = re.search(rb"UIDNEXT (\d+)", d[0] if isinstance(d[0], bytes) else d[0].encode())
    return int(m.group(1)) if m else None


def main():
    if os.environ.get("IGNORE_HOURS", "") != "1" and not work_now():
        cm.log("근무 시간(평일 08~20시, 공휴일 제외)이 아니라 확인하지 않고 끝냄")
        return
    du = cm.cred("DAUM_USER", "다음 메일 주소", False)
    dp = cm.cred("DAUM_PASS", "다음 비밀번호(앱 비밀번호)")
    gas_url = os.environ.get("GAS_URL", "").strip()
    if not gas_url:
        sys.exit("GAS_URL 필요")
    since = os.environ.get("SINCE_DATE", "").strip()
    if not since:
        days = int(os.environ.get("DAYS", "7") or 7)
        since = (datetime.now(cm.KST) - timedelta(days=days)).strftime("%d-%b-%Y")
    g = LabelReceiver(gas_url)
    loop_min = float(os.environ.get("LOOP_MINUTES", "0") or 0)
    interval = int(os.environ.get("INTERVAL_SECONDS", "60") or 60)
    end = time.time() + loop_min * 60
    n = None
    last = {}      # 폴더 -> 이미 본 마지막 UID
    seen_next = {} # 폴더 -> 마지막으로 본 UIDNEXT
    folders = []
    total_fail = 0
    while True:
        try:
            if n is None:
                n = cm.ReadOnlyIMAP(HOST, 993)
                n.login(du, dp)
                folders = list_folders(n)
                cm.log("확인할 폴더 %d개: %s" % (len(folders), ", ".join(nm for _, nm in folders)))
                qt = os.environ.get("QUOTE_TEST_DAYS", "").strip()
                if qt:
                    quote_test(n, int(qt))
                    os.environ["QUOTE_TEST_DAYS"] = ""
            copied_any = 0
            for raw, name in folders:
                nx = uidnext(n, raw)
                if raw in last and nx is not None and seen_next.get(raw) == nx:
                    continue  # 바뀐 것 없음
                typ, _ = n.select(q(raw), readonly=True)  # EXAMINE
                if typ != "OK":
                    continue
                if raw in last:
                    typ, data = n.uid("SEARCH", None, "UID", "%d:*" % (last[raw] + 1))
                else:
                    typ, data = n.uid("SEARCH", None, "SINCE", since)
                uids = [u for u in (data[0].split() if data and data[0] else []) if int(u) > last.get(raw, 0)]
                if uids:
                    cm.log("[%s]" % name)
                    g.label = "" if name.upper() == "INBOX" else name
                    f, c = cm.copy_uids(n, g, uids)
                    total_fail += f
                    copied_any += c
                    if not f:  # 실패한 메일이 있으면 다음 확인 때 다시 시도(이미 넣은 건 Message-ID 로 건너뜀)
                        last[raw] = max(last.get(raw, 0), max(int(u) for u in uids))
                elif raw not in last:
                    typ, d = n.uid("SEARCH", None, "ALL")
                    allu = d[0].split() if d and d[0] else []
                    last[raw] = int(allu[-1]) if allu else 0
                seen_next[raw] = nx
            if copied_any:
                ping_sheet()
            if QUOTES:
                process_quotes()
        except Exception as e:
            cm.log("연결 오류, 다시 연결:", type(e).__name__, str(e)[:120])
            try:
                n and n.logout()
            except Exception:
                pass
            n = None
        if time.time() + interval > end:
            break
        if os.environ.get("IGNORE_HOURS", "") != "1" and not work_now():
            cm.log("근무 시간이 끝나 멈춤")
            break
        time.sleep(interval)
    try:
        n and n.logout()
    except Exception:
        pass
    if total_fail and not loop_min:
        sys.exit(1)


if __name__ == "__main__":
    main()
