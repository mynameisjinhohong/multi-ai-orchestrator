# Project Direction Contract

`PROJECT_DIRECTION.md`는 대상 저장소의 장기적인 제품·디자인·아키텍처·운영 방향을 담는 정본 문서다.
특정 티켓 문구나 오래된 산출물보다 우선하며, 모든 planner, worker, image worker, plan reviewer, PR reviewer가 작업 전에 참고한다.

## Required Structure

대상 저장소 루트의 문서는 아래 섹션을 순서대로 유지해야 한다.

```markdown
# Project Direction

## Project Goal

## Current Direction

## Non-Goals

## Canonical References

## Direction Change Policy

## Direction Change Log
```

각 섹션에는 다음 내용을 기록한다.

- `Project Goal`: 프로젝트가 최종적으로 달성하려는 결과
- `Current Direction`: 현재 확정된 제품, 경험, 디자인, 아키텍처, 운영 방향
- `Non-Goals`: 현재 방향에서 명시적으로 배제한 결과
- `Canonical References`: 에이전트가 우선 확인해야 하는 코드, 문서, 이미지, 명세
- `Direction Change Policy`: 어떤 변경이 이 문서를 갱신해야 하는지에 대한 규칙
- `Direction Change Log`: 변경 결정과 근거 티켓 또는 사람의 승인 기록

## Worker Report Contract

worker와 image worker는 결과 JSON에 다음 필드를 보고한다.

- `consumed_context`: 실제로 읽은 정본 문서 경로
- `direction_impact`: `none | aligned | updated | conflict`
- `direction_notes`: 현재 방향과의 정합성 또는 변경 내용을 설명하는 짧은 기록

`PROJECT_DIRECTION.md`가 있는 프로젝트에서는 반드시 문서를 읽고 `aligned`, `updated`, `conflict` 중 하나를 보고해야 한다.
문서를 실제로 변경한 경우에만 `updated`를 사용할 수 있으며, 변경했는데 `updated`를 보고하지 않거나 그 반대인 경우 deterministic evaluation에서 차단된다.

## Update Policy

다음과 같은 장기적 결정이 생기거나 바뀌면 `PROJECT_DIRECTION.md`와 `Direction Change Log`를 함께 갱신한다.

- 제품 목표 또는 핵심 사용 경험
- 시각 언어와 대표 기준 시안
- 주요 아키텍처와 실행 구조
- 정본으로 삼는 코드, 문서, 에셋
- 배포, 보안, 운영상의 지속적인 제약

일상적인 버그 수정, 내부 구현 세부사항, 한 번만 사용하는 작업 절차는 방향성 문서에 기록하지 않는다.
요청이 현재 방향과 충돌하면서 명시적인 방향 변경 승인이 없다면 worker는 조용히 다른 결과를 만들지 않고 `conflict`로 보고한다.
