"""표준 설정 키(target_key) 사전.

법령 변경 항목과 고객사 ERP 설정값을 연결하는 공통 키. kind 별로 판정 규칙이 다르다.
  rate      : 법정 요율/기준값. 고객사 설정이 개정값과 다르면 '변경 필요'
  limit     : 비과세 한도. 해당 비과세 항목을 지급하는 고객사만 대상
  floor     : 최저 기준(최저임금). 대표 케이스 통상시급과 비교
  multiplier: 가산율 등 하한 기준. 고객 규정값이 개정값 미만이면 '변경 필요'
  scope     : 해석이 필요한 범위 변경(통상임금 범위 등). 규칙으로 확정하지 않고 전문가 검토
"""

CATALOG = {
    "min_wage.hourly": dict(label="최저임금(시급)", unit="원", kind="floor", domain="PAYROLL",
                            keywords=["최저임금", "시간급"]),
    "ins.np.rate": dict(label="국민연금 보험료율(총)", unit="%", kind="rate", domain="INSURANCE",
                        keywords=["국민연금", "연금보험료", "보험료율"]),
    "ins.np.upper": dict(label="국민연금 기준소득월액 상한", unit="원", kind="rate", domain="INSURANCE",
                         keywords=["기준소득월액", "상한액"]),
    "ins.np.lower": dict(label="국민연금 기준소득월액 하한", unit="원", kind="rate", domain="INSURANCE",
                         keywords=["기준소득월액", "하한액"]),
    "ins.hi.rate": dict(label="건강보험료율(총)", unit="%", kind="rate", domain="INSURANCE",
                        keywords=["건강보험", "보험료율"]),
    "ins.ltc.ratio": dict(label="장기요양보험료(건보료 대비)", unit="%", kind="rate", domain="INSURANCE",
                          keywords=["장기요양"]),
    "ins.ei.employee_rate": dict(label="고용보험 실업급여 근로자 요율", unit="%", kind="rate",
                                 domain="INSURANCE", keywords=["고용보험", "실업급여"]),
    "ins.ei.employer_rate": dict(label="고용보험 사업주 요율(합계)", unit="%", kind="rate",
                                 domain="INSURANCE", keywords=["고용안정", "직업능력개발"]),
    "ins.ia.rate": dict(label="산재보험료율(고객사 업종)", unit="%", kind="client", domain="INSURANCE",
                        keywords=["산업재해보상보험", "산재보험료율"]),
    "nontax.meal.limit": dict(label="식대 비과세 월 한도", unit="원", kind="limit", domain="WHT",
                              nontax_code="meal", keywords=["식사", "식대", "식사대"]),
    "nontax.childcare.limit": dict(label="출산·보육수당 비과세 월 한도", unit="원", kind="limit",
                                   domain="WHT", nontax_code="childcare", keywords=["보육", "출산"]),
    "nontax.car.limit": dict(label="자가운전보조금 비과세 월 한도", unit="원", kind="limit", domain="WHT",
                             nontax_code="car", keywords=["자가운전", "차량"]),
    "wage.overtime.rate": dict(label="연장근로 가산율", unit="%", kind="multiplier", domain="ATTENDANCE",
                               rule_type="OVERTIME", param="rate", keywords=["연장근로", "가산"]),
    "wage.night.rate": dict(label="야간근로 가산율", unit="%", kind="multiplier", domain="ATTENDANCE",
                            rule_type="NIGHT", param="rate", keywords=["야간근로"]),
    "wage.holiday.rate": dict(label="휴일근로 가산율(8시간 이내)", unit="%", kind="multiplier", domain="ATTENDANCE",
                              rule_type="HOLIDAY", param="rate", keywords=["휴일근로"]),
    "wage.holiday_over8.rate": dict(label="휴일근로 가산율(8시간 초과)", unit="%", kind="multiplier",
                                    domain="ATTENDANCE", rule_type="HOLIDAY", param="rate_over8",
                                    keywords=["8시간을 초과한 휴일근로"]),
    "ins.hi.premium_upper": dict(label="건강보험 월 보험료 상한(근로자분)", unit="원", kind="rate", domain="INSURANCE",
                                 keywords=["보험료 상한"]),
    "ins.hi.premium_lower": dict(label="건강보험 월 보험료 하한(근로자분)", unit="원", kind="rate", domain="INSURANCE",
                                 keywords=["보험료 하한"]),
    "wage.ordinary.scope": dict(label="통상임금 범위(정기상여 등)", unit="", kind="scope", domain="PAYROLL",
                                keywords=["통상임금", "고정성", "재직"]),
}

NONTAX_TO_KEY = {v["nontax_code"]: k for k, v in CATALOG.items() if v.get("nontax_code")}


def label(key):
    return CATALOG.get(key, {}).get("label", key or "-")


def guess_key(text):
    """조문 텍스트로 target_key 추정 (오프라인 분석용). 키워드 일치 수가 가장 많은 키."""
    best, score = None, 0
    for key, meta in CATALOG.items():
        s = sum(1 for kw in meta["keywords"] if kw in text)
        if s > score:
            best, score = key, s
    return best, score
