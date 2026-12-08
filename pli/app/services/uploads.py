"""업로드 파일 검증: 확장자 + 실제 파일 시그니처(매직 바이트) 확인. 확장자만 바꾼 파일을 막는다."""
from pathlib import Path

MAGIC = {
    ".xlsx": (b"PK\x03\x04",),
    ".docx": (b"PK\x03\x04",),
    ".pdf": (b"%PDF",),
    ".png": (b"\x89PNG",),
    ".jpg": (b"\xff\xd8\xff",),
    ".jpeg": (b"\xff\xd8\xff",),
    ".csv": None,  # 텍스트
}


def check_upload(f, allowed):
    if not f or not f.filename:
        raise ValueError("파일을 선택하세요.")
    ext = Path(f.filename).suffix.lower()
    if ext not in allowed:
        raise ValueError(f"허용되지 않은 형식입니다. ({', '.join(sorted(allowed))})")
    head = f.stream.read(8)
    f.stream.seek(0)
    sigs = MAGIC.get(ext)
    if sigs and not any(head.startswith(s) for s in sigs):
        raise ValueError("파일 내용이 확장자와 맞지 않습니다(손상되었거나 다른 형식).")
    if ext == ".csv" and b"\x00" in head:
        raise ValueError("CSV 텍스트 파일이 아닙니다.")
    return ext
