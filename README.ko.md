# Multi AI Orchestrator

한국어 | [English](README.md)

Multi AI Orchestrator는 여러 AI 도구를 하나의 로컬 AI 오피스 안에서 조율해 소프트웨어 작업을 계획, 실행, 검토해보는 실험적인 프로젝트입니다.

이 프로젝트는 처음에는 Jira, GitHub, Slack을 연결한 자동화 실험으로 시작했고, 이후에는 AI 직원을 고용하고 역할을 배정하며 작업을 맡기고 검토하는 **AI Office** 인터페이스로 발전했습니다.

이 저장소는 실험 결과를 공개 아카이브이자 출발점으로 남긴 것입니다. 공개본은 의도적으로 빈 오피스 상태로 제공됩니다. 개인 Jira 프로젝트, Slack 웹훅, 대상 저장소, provider registry, 런타임 DB는 포함되어 있지 않습니다.

## 실험 동기

이 프로젝트는 "AI에게 일을 시킬 때, 작업이 끝날 때마다 사람이 새 지시를 주는 방식은 너무 비효율적이지 않을까?"라는 문제의식에서 시작했습니다.

회사에서 관리자가 부하직원에게 방향성과 할 일을 정리해두면 직원들이 각자 일을 가져가서 처리하듯, 주말처럼 시간이 많을 때 해야 할 일을 잔뜩 작성해두고 평일에 사용자가 회사에서 일하는 동안에도 AI들이 알아서 작업을 진행하는 시스템을 만들고자 했습니다.

목표는 크게 세 가지였습니다.

- 일을 미리 작성해두면 AI들이 순차적으로 배정받아 작업을 진행하고, 최종 검수는 사람이 담당합니다.
- 여러 LLM에 Planner, Worker, Reviewer, Secretary 같은 역할을 나누어 배정해 한 모델의 편향이나 실수를 다른 모델이 검토하도록 합니다.
- GUI에 오피스 콘셉트를 넣어, 단순한 자동화 도구가 아니라 정말 자신의 작은 AI 회사를 운영하는 듯한 재미를 느낄 수 있게 합니다.

개발 방식은 바이브 코딩에 가까웠습니다. AI 코딩 도구와 계속 대화하며 아이디어를 빠르게 구현하고, 실제 사용하면서 구조와 기능을 계속 바꾸는 방식으로 만들었습니다.

## 실험 결과와 중단 이유

실험 결과, 이 방식은 유용한 아이디어를 남겼지만 현재 형태로는 실패한 프로토타입으로 판단했습니다.

실제로 사용해보니 강한 LLM과 한 세션에서 계속 대화하며 개발하는 방식보다, 여러 AI에게 작업을 나누고 오케스트레이터가 조율하게 하는 방식이 더 느렸습니다. 특히 많은 일을 미리 작성해두면 계획, 작업, 리뷰, 재작업 사이에서 맥락이 자주 증발했고, 하위 에이전트들이 이전 결정이나 전체 방향성을 놓쳐 작업이 꼬이는 일이 많았습니다.

또한 의존성, Pull Request 충돌, 재작업 큐, 사용량 제한, 수동 승인 같은 병목이 계속 생겼고, 결과적으로 사람의 개입이 생각보다 많이 필요했습니다.

그래서 이 프로젝트는 일단 실험 실패로 마무리하고, 지금까지 만들어둔 결과물을 공개 저장소로 남깁니다. 추후에는 이 경험을 바탕으로 별도의 회고를 작성할 예정입니다.

## 무엇을 하나요?

- 로컬 FastAPI 기반 관리자/AI Office GUI를 실행합니다.
- 오케스트레이션 상태를 `var/` 아래의 로컬 SQLite 파일에 저장합니다.
- 설정하면 Jira, GitHub, Slack, Gemini, Claude CLI, Codex CLI, Ollama, OpenAI-compatible provider와 연결할 수 있습니다.
- 작업별 git worktree를 만들어 AI worker가 격리된 환경에서 작업하도록 합니다.
- 계획, 서브태스크, Pull Request, 의존성, 민감 산출물 승인, 제안 사항, 프리뷰, 유지보수 패치를 추적합니다.
- AI Office 비서가 현재 상태를 설명하고, 권한 설정에 따라 오케스트레이터 유지보수 패치를 제안하거나 생성할 수 있습니다.
- 정기 오케스트레이션은 GUI가 열려 있는 동안에만 실행됩니다. 오피스를 닫으면 자동 작업도 함께 멈춥니다.

## 현재 상태

이 프로젝트는 프로덕션 소프트웨어가 아니라 연구/실험용 프로토타입입니다.

알려진 한계:

- 강한 LLM과 직접 대화하며 pair-programming하는 방식보다 오케스트레이션 흐름이 더 번거로울 수 있습니다.
- Jira/GitHub 동기화와 PR 병합 흐름은 아직 실험적입니다.
- AI Office UX는 의도적으로 게임스럽게 만든 프로토타입 품질입니다.
- 처음에는 빈 오피스 모드에서 시작하고, 통합 기능을 하나씩 추가하는 것을 권장합니다.

## AI Office 화면

기본 진입 화면은 AI Office Town입니다. 책상, 서류, 비서, 고용 가능한 AI 직원이 오피스 안의 상호작용처럼 표현됩니다.

![AI Office 전체 화면](docs/images/ai-office-overview.png)

Guide 패널에서는 AI Office가 무엇이고, 어떻게 설정하고 사용하는지 확인할 수 있습니다.

![AI Office 가이드](docs/images/ai-office-guide.png)

AI 고용 패널에서는 CLI 도구, 로컬 모델, OpenAI-compatible API 같은 provider를 등록할 수 있습니다.

![AI Office 고용 화면](docs/images/ai-office-hiring.png)

## 요구 사항

- Python 3.9+
- `git`
- 선택: GitHub 자동화를 위한 GitHub CLI (`gh`)
- 선택: Codex CLI
- 선택: Claude CLI
- 선택: Gemini API key
- 선택: Ollama 또는 다른 로컬 모델 런타임
- 선택: Jira Cloud API token
- 선택: Slack incoming webhook

## 빠른 시작: 빈 AI Office

가상환경을 만들고 활성화합니다.

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -e .
```

빈 오피스 프로필을 실행합니다.

```bash
bash scripts/run-empty-office.sh
```

브라우저에서 엽니다.

```text
http://127.0.0.1:8776/
```

빈 오피스는 고용된 AI provider가 없는 상태로 시작합니다. 오피스 UI에서 provider를 추가하고 각 자리/역할에 배정할 수 있습니다.

## 통합 설정

예시 환경 파일을 복사합니다.

```bash
cp .env.example .env
```

필요한 값만 채워 넣으세요. `.env`는 개인 파일로 유지해야 합니다.

자주 쓰는 설정:

```bash
GITHUB_REPOSITORY=your-org/your-repo
REPO_ROOT=/absolute/path/to/your/local/repo
DEFAULT_BASE_BRANCH=main
PROJECT_ADAPTER=web_app
GUI_SCHEDULER_ENABLED=false
GUI_SCHEDULER_INTERVAL_MINUTES=60
```

Jira와 Slack은 선택 사항입니다. 해당 흐름을 실제로 쓰기 전까지는 비워두어도 됩니다.

## AI Provider 고용

AI Office는 UI 또는 provider registry JSON 파일을 통해 provider 정의를 등록할 수 있습니다.

예시 provider registry:

```bash
cp examples/providers.example.json var/providers.json
```

Provider 예시:

- DeepSeek 또는 사내 gateway 같은 OpenAI-compatible API
- Ollama 같은 로컬 CLI provider
- CLI나 API key가 준비된 Codex, Claude, Gemini built-in 통합

## 메인 GUI 실행

`.env`를 설정한 뒤 실행합니다.

```bash
python3 -m multi_ai_orchestrator.cli init-db
python3 -m multi_ai_orchestrator.cli doctor
python3 -m multi_ai_orchestrator.cli gui
```

기본 URL:

```text
http://127.0.0.1:8765/
```

오케스트레이션을 수동으로 한 번 실행하려면:

```bash
python3 -m multi_ai_orchestrator.cli run-once
```

## GUI 종속 스케줄러

이 프로젝트는 기본적으로 GUI와 분리된 백그라운드 스케줄러를 설치하지 않습니다.

정기 오케스트레이션은 GUI 프로세스가 소유합니다.

- `python3 -m multi_ai_orchestrator.cli gui`로 GUI를 시작합니다.
- Dashboard 또는 Settings를 엽니다.
- GUI Scheduler를 켜고 실행 간격을 선택합니다.
- GUI가 살아 있는 동안 `run-once`가 주기적으로 실행됩니다.
- GUI 터미널/프로세스를 종료하면 scheduler가 멈추고, GUI가 시작한 run도 종료됩니다.

이 동작은 의도된 설계입니다. AI Office는 사용자가 명시적으로 연 로컬 앱처럼 동작해야 하며, 닫은 뒤에도 숨어서 계속 일하는 daemon처럼 동작하지 않아야 합니다.

수동 `run-once`는 디버깅이나 일회성 점검용으로 남아 있지만, 분리된 반복 scheduler로 쓰지는 않습니다.

## 런타임 파일

런타임 파일은 `var/` 아래에 생성되며 git에서 무시됩니다.

커밋하지 말아야 할 파일:

- `.env`
- `var/orchestrator.db`
- `var/runtime_overrides.json`
- 개인 provider 정보가 들어 있는 `var/providers.json`
- `var/worktrees/`
- `var/reference-workspaces/`
- 로그, lock, preview, handoff, maintenance workspace

## Project Adapter

오케스트레이터는 프로젝트 종류에 따라 실행 정책을 조정하기 위해 project adapter를 사용합니다.

주요 adapter 값:

- `web_app`
- `static_site`
- `python_service`
- `unity_game`
- `godot_game`
- `docs_project`

## 비서 권한

AI Office 비서는 권한 수준을 설정할 수 있습니다.

- `proposal`: 설명과 제안만 수행합니다.
- `draft`: 유지보수 초안을 만들고, 적용은 사람이 승인합니다.
- `auto_apply`: 성공적으로 검증된 유지보수 패치를 자동 적용합니다.

`auto_apply`는 위험할 수 있습니다. 개인 실험 환경이나 disposable 환경에서만 사용하는 것을 권장합니다.

## 안전 메모

- 빈 오피스에서 시작하세요.
- Provider는 한 번에 하나씩 추가하세요.
- 정기 실행은 GUI 종속으로 유지하면, 오피스를 닫는 것만으로 자동화를 멈출 수 있습니다.
- 테스트할 때는 disposable target repository를 사용하세요.
- 생성된 Pull Request는 사람이 직접 검토하세요.
- 비밀값은 `.env` 또는 shell environment에만 보관하세요.

## 라이선스

MIT. 자세한 내용은 `LICENSE`를 참고하세요.
