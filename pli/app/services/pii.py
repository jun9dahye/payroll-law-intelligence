"""개인정보 마스킹. 외부 AI 로 보내는 모든 텍스트는 mask() 를 통과해야 한다."""
import re

PATTERNS = [
    ("RRN", re.compile(r"\b\d{6}\s?-\s?[1-8]\d{6}\b")),             # 주민·외국인등록번호
    ("RRN", re.compile(r"\b\d{2}(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])[1-8]\d{6}\b")),
    ("CARD", re.compile(r"\b\d{4}-\d{4}-\d{4}-\d{4}\b")),
    ("ACCOUNT", re.compile(r"\b\d{3,6}-\d{2,6}-\d{2,7}(-\d{1,3})?\b")),  # 계좌번호
    ("PHONE", re.compile(r"\b01[016789][-\s]?\d{3,4}[-\s]?\d{4}\b")),
    ("PHONE", re.compile(r"\b0\d{1,2}-\d{3,4}-\d{4}\b")),
    ("EMAIL", re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b")),
    # "성명: 홍길동", "이름 홍길동" 형태
    ("NAME", re.compile(r"(?<=성명[:\s])\s*[가-힣]{2,4}|(?<=이름[:\s])\s*[가-힣]{2,4}")),
]

# 남아 있으면 외부 전송을 막는 패턴 (마스킹 실패 탐지)
BLOCK_PATTERNS = [PATTERNS[0][1], PATTERNS[1][1]]


def mask(text):
    """(마스킹된 텍스트, 마스킹 건수)"""
    if not text:
        return text or "", 0
    total = 0
    out = text
    for tag, pat in PATTERNS:
        out, n = pat.subn(f"[{tag}]", out)
        total += n
    return out, total


def assert_clean(text):
    for pat in BLOCK_PATTERNS:
        if pat.search(text or ""):
            raise ValueError("마스킹되지 않은 주민등록번호 패턴이 있어 외부 AI 전송을 차단했습니다.")
    return True
