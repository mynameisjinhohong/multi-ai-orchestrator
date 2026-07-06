# Soft Task Scope Overlap Guard

## Why

기존 `allowed_paths`는 안전성과 평가에는 도움이 되었지만, 작업 간 겹침을 조율하는 용도로 쓰기에는 너무 경직되어 있었다. 특히 `OFFICE-21`과 `OFFICE-38`처럼:

- 서로 다른 PR이 같은 화면 계층을 다시 만들고
- 같은 앱 루트 또는 중첩된 앱 루트를 건드리고
- `layout.tsx`, `page.tsx`, `globals.css`, `package.json` 같은 공유 셸 파일을 같이 바꾸는

경우에는 실제 실패 전에 `병렬 진행 자체가 위험하다`는 신호를 잡아야 했다.

이 설계는 그 문제를 해결하기 위해 `scope`를 하드 제한이 아니라 **soft scheduling metadata**로 도입한다.

## Core Principles

### 1. Soft scope is not a write barrier

`task_scope`는 `allowed_paths`처럼 “여기 밖을 바꾸면 실패”를 뜻하지 않는다.

`task_scope`는 오직:

- 작업 간 겹침 감지
- 실행 전 Wait 전환
- GUI의 사람 승인 요청
- scope drift 관찰

에만 사용한다.

### 2. Hard safety stays separate

실제 안전 규칙은 여전히 아래가 맡는다.

- 저장소 밖 수정 금지
- 민감 파일 PR 금지
- profile/adapter 기반 allowed path 확장
- deterministic evaluator

즉 `hard safety`와 `soft scope`는 역할이 다르다.

### 3. Overlap is a scheduling concern

겹침은 “실패”가 아니라 “지금 이 둘을 같이 돌려도 되는가”의 문제다.

그래서 overlap의 결과는:

- `safe`
- `review_needed`
- `hard_conflict`

의 세 단계뿐이다.

## Scope Model

현재 subtask마다 선택적으로 다음 scope를 가진다.

- `package_root`
- `owned_paths`
- `shared_targets`
- `ui_surfaces`
- `artifact_kind`
- `mutation_level`

이 값은:

1. planner/worker가 직접 줄 수도 있고
2. 메타데이터가 없으면 오케스트레이터가 deterministic inference로 채운다

## Current Web Adapter Rules

`web_app`와 `static_site` adapter에서는 다음 신호를 강하게 본다.

- nested / same `package_root`
- `page.tsx`, `layout.tsx`, `globals.css`, `package.json`, `next.config.*`, `next-env.d.ts`
- `home`, `chatbot`, `hero`, `settings` 같은 `ui_surface`
- `scaffold`, `setup`, `refactor` 같은 `mutation_level`

예:

- `OFFICE-21`: scaffold 성격의 앱 골격 작업
- `OFFICE-38`: 홈/챗봇 패널 구조 작업

두 작업이 서로 nested package root와 shared shell target을 가지면 `hard_conflict`가 된다.

## Pipeline Behavior

`_process_queued_subtasks()`는 dependency gate 전에 overlap gate를 확인한다.

### If `safe`

- 그대로 실행

### If `review_needed`

- `task_overlap_alerts`에 pending 저장
- Jira는 `Wait`
- GUI `Request Task List`에 승인 요청 노출

### If `hard_conflict`

- 동일하게 pending 저장
- Jira는 `Wait`
- 사람이 `승인 후 계속`하기 전에는 실행하지 않음

## State and GUI

새 저장 구조:

- `task_overlap_alerts`

상태:

- `pending`
- `approved`
- `resolved`

GUI:

- `Request Task List > 작업 범위 충돌 검토 요청`
- 사람이 `승인 후 계속`을 누르면 해당 pair는 `approved`
- 이후 동일한 conflict가 유지돼도 그 pair는 게이트를 통과
- conflict 자체가 사라지면 자동으로 `resolved`

## Scope Drift

현재 구현은 overlap 감지를 먼저 넣었고, 이후 단계로 `predicted scope`와 `actual changed files`의 차이를 `scope drift` 이벤트로 더 자세히 기록할 수 있다.

초기 버전의 원칙은:

- drift는 경고/로그 대상
- drift 자체를 즉시 실패 조건으로 삼지 않음

## Why this is more flexible than allowed_paths

이 구조는 “바꾸면 안 되는 범위”를 더 세게 만드는 것이 아니라:

- 병렬 가능한 작업은 계속 병렬로 두고
- 정말 위험한 겹침만 자동 Wait로 빼며
- 애매한 것은 사람 승인으로 넘긴다

는 점에서 훨씬 유연하다.

즉, 이 설계는 웹 전용 하드코딩을 늘리는 것이 아니라, 이후 게임 프로젝트에서도 그대로 재사용 가능한 **scheduling guard layer**를 추가하는 것이다.
