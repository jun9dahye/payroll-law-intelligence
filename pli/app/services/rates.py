"""기준표(rate_tables)·간이세액표(wht_table_rows) 조회. 모든 법정 기준값은 적용 기간·출처와 함께 관리한다."""
from ..models import RateTable, WhtTableRow


def as_of(day):
    """day(YYYY-MM-DD) 시점에 유효한 ({key: value}, {key: RateTable})."""
    rows = (RateTable.query.filter(RateTable.valid_from <= day)
            .filter((RateTable.valid_to.is_(None)) | (RateTable.valid_to >= day))
            .order_by(RateTable.key, RateTable.valid_from).all())
    out, src = {}, {}
    for r in rows:  # 같은 key 는 가장 늦게 시작한 값이 이긴다
        out[r.key] = r.value
        src[r.key] = r
    return out, src


def wht_lookup(day):
    """day 시점 간이세액표 조회 함수. 표가 없으면 None (→ 계산 엔진이 근사 산식 사용)."""
    vf = (WhtTableRow.query.with_entities(WhtTableRow.valid_from)
          .filter(WhtTableRow.valid_from <= day).order_by(WhtTableRow.valid_from.desc()).first())
    if not vf:
        return None
    valid_from = vf[0]
    cache = {}

    def lookup(monthly_taxable, dependents):
        k = (monthly_taxable, dependents)
        if k not in cache:
            dep = min(max(int(dependents or 1), 1), 11)
            row = (WhtTableRow.query.filter(WhtTableRow.valid_from == valid_from, WhtTableRow.dependents == dep,
                                            WhtTableRow.pay_from <= monthly_taxable,
                                            WhtTableRow.pay_to > monthly_taxable).first())
            cache[k] = row.tax if row else None  # 표 범위 밖 → 근사 산식
        return cache[k]

    lookup.valid_from = valid_from
    return lookup
