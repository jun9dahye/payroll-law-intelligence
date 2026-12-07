"""기준표(rate_tables) 조회."""
from ..models import RateTable


def as_of(day):
    """day(YYYY-MM-DD) 시점에 유효한 {key: value}."""
    rows = (RateTable.query.filter(RateTable.valid_from <= day)
            .filter((RateTable.valid_to.is_(None)) | (RateTable.valid_to >= day))
            .order_by(RateTable.key, RateTable.valid_from).all())
    out, src = {}, {}
    for r in rows:  # 같은 key 는 가장 늦게 시작한 값이 이긴다
        out[r.key] = r.value
        src[r.key] = r
    return out, src
