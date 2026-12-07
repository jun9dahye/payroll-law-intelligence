# Payroll Law Intelligence (PLI)

세법·노동법 개정사항을 수집·분석하고, 고객사별 급여 설정과 대조해 영향 판정 → 시뮬레이션 → 문서 생성 → 조치 워크플로까지 이어 주는 사내 도구입니다.
Flask + SQLite, 이트너스 CI 적용. 설계 문서: `../PRD_Payroll_Law_Intelligence.html`

> 모든 고객사·임직원 데이터는 **가상 데이터**입니다. 실제 임직원 이름·주민번호·개인별 급여를 입력하지 마세요.

## 1. 설치

```powershell
cd C:\Users\ETNERS\Desktop\개발요청2\pli
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env      # SECRET_KEY 등 값 채우기
```

## 2. 데모 데이터 생성

```powershell
flask --app run seed --reset
```

사용자 5명, 가상 고객사 6곳, 법령 개정 5건(최저임금·국민연금·건강보험·통상임금 지침·가상 식대 개정안)을 만들고 영향 분석까지 실행합니다.
로그인 계정(사번)과 데모 비밀번호는 `seeds/seed_data.py` 의 `USERS`, `DEMO_PASSWORD` 를 확인하세요. 운영 전에는 반드시 변경해야 합니다.

| 사번 | 역할 | 비고 |
|---|---|---|
| admin | 관리자 | 사용자·담당 배정·요율표·감사 로그 |
| consult1 / consult2 | 컨설턴트 | 담당 고객사만 조회·수정 |
| review1 | 검토자 | 변경 항목 승인, 조치 검수 완료 |
| viewer1 | 조회자 | 읽기 전용 |

## 3. 실행

```powershell
flask --app run run --debug          # 개발 (http://127.0.0.1:5000)
python run.py                        # 운영형 실행, waitress (http://127.0.0.1:8000)
```

기타 CLI: `flask --app run collect` (법령 수집), `flask --app run notify` (기한 알림 생성)

## 4. AI 설정

`PLI_AI_MODE` = `auto`(기본) / `claude` / `offline`

- **auto**: Claude 자격증명(`ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, 또는 `ant auth login` 프로필)이 있으면 Claude, 없으면 오프라인 규칙 분석.
- **offline**: 키워드·수치 비교 기반 규칙 분석. 인터넷 없이 동작하며 테스트도 이 모드로 실행됩니다.
- 모델은 `PLI_AI_MODEL`(기본 `claude-opus-5-5`), 추론 강도는 `PLI_AI_EFFORT`(기본 `medium`).
- 요청에는 서버 측 fallback(`server-side-fallback-2026-07-01` 베타, `fallbacks="default"`)이 켜져 있어, 지정 모델이 일시적으로 응답하지 못하면 서버가 대체 모델로 처리합니다.

AI 결과에는 다음 가드레일이 항상 적용됩니다.

- 외부 전송 전 PII 마스킹(주민번호·전화·계좌·이메일), 마스킹 후에도 주민번호 패턴이 남으면 전송 차단
- 인용문이 실제 조문 원문에 있는지 검증, 추출 수치가 원문 수치와 일치하는지 교차 검증
- 신뢰도 0.7 미만, 표준 항목 외, 해석 사안 → **전문가 검토(NEEDS_EXPERT)**
- AI 추출 항목은 모두 DRAFT. 검토자(본인 외)가 의견과 함께 승인해야 CONFIRMED
- 입법예고·국회 계류 등 미확정 법령은 "예정" 표시, ERP 변경 요청서 생성 불가

## 5. 법령 수집 (선택)

`.env` 에 `LAW_API_OC`(국가법령정보 공동활용 Open API 인증키)를 넣으면 관리 화면/CLI 에서 law.go.kr 목록 수집이 동작합니다. `PLI_SCHEDULER=1` 이면 07:00 수집, 08:00 알림을 앱 안에서 실행합니다.

## 6. 테스트

```powershell
python -m pytest -q
```

계산 엔진(손 검산 값), 판정 로직, PII 마스킹, 인용 검증, 고객사 접근 권한(403), 자기 승인 금지, 미확정 법령 ERP 요청서 차단, 감사 로그 UPDATE/DELETE 차단, 전체 화면 렌더링 등을 확인합니다.

## 7. 보안 설계 요약

- 고객사별 담당 배정으로 접근 분리, 비배정 고객사 접근 시 403 + 감사 로그
- 로그인 5회 실패 시 계정 잠금, CSRF 보호
- 감사 로그는 SQLite 트리거로 수정·삭제 불가(INSERT ONLY)
- ERP 는 직접 변경하지 않음: 변경 요청서·체크리스트를 만들고, 반영·검수는 사람이 승인
- 조치 검수 완료는 검토자만, 체크리스트 3항목 필수, 본인이 진행한 건 본인 검수 불가

## 8. PRD 대비 달라진 점

| PRD | 구현 | 사유 |
|---|---|---|
| 백그라운드 job API | 요청 안에서 동기 처리 | 단일 서버·소규모 데이터에서 충분, 구조 단순화 |
| 임베딩 + 벡터 검색 RAG | SQLite FTS5(BM25) 검색 | 외부 의존 없이 동작. 필요 시 교체 가능 |
| PDF 문서 출력 | 인쇄 화면(브라우저 PDF 저장) + DOCX/XLSX | 한글 폰트 PDF 엔진 의존 제거 |
| 근로소득 간이세액표 | 연간 환산 근사 산식 | 시뮬레이션은 개정 전후 **차이** 확인용. 정확한 세액은 ERP 기준 |

## 9. 폴더 구조

```
app/
  models.py        테이블·상수, SQLite 트리거/FTS DDL
  security.py      역할·고객사 접근 제어
  services/        calc(급여 계산) ai(분석·가드레일) matcher(영향 판정) simulation
                   workflow docgen notify collector importer rag pii rates audit
  views/           auth dashboard laws clients impact simulation reports actions admin api
  templates/ static/
seeds/seed_data.py 가상 데모 데이터
tests/             pytest
```
