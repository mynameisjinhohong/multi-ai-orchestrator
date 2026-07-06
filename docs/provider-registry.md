# AI Provider Registry

AI Office는 기본 제공 AI(Codex, Claude, Gemini, Ollama) 외에도 사용자가 보유한 AI를 `providers.json`에 등록해 오피스 직원 후보로 표시할 수 있습니다.

## Runtime Keys

- `PROVIDER_REGISTRY_PATH`: custom provider 목록을 저장하는 JSON 파일 경로입니다. 기본값은 `var/providers.json`입니다.
- `OFFICE_PROVIDER_MODE`: `auto`면 built-in AI와 custom AI를 함께 보여주고, `empty`면 custom AI만 보여줍니다. 공개 사용자 온보딩 테스트에는 `empty`가 좋습니다.

## Provider Shape

```json
{
  "providers": [
    {
      "key": "deepseek",
      "name": "DeepSeek",
      "provider_type": "openai_compatible",
      "model": "deepseek-chat",
      "api_key_env": "DEEPSEEK_API_KEY",
      "base_url": "https://api.deepseek.com/v1",
      "notes": "OpenAI-compatible API로 붙인 DeepSeek 직원"
    }
  ]
}
```

## Supported Provider Types

- `openai_compatible`: OpenAI-compatible API 서버입니다. 예: DeepSeek, 사내 gateway, LiteLLM.
- `custom_cli`: 사용자가 설치한 CLI를 호출하는 provider 후보입니다.
- `local_cli`: Ollama, LM Studio CLI 등 로컬 실행 모델 후보입니다.

## Type별 입력 필드

- `openai_compatible`: `model`, `api_key_env`, `base_url`을 입력합니다. `command`는 사용하지 않습니다.
- `custom_cli`: 로컬에서 실행 가능한 `command`를 입력합니다. `api_key_env`, `base_url`은 사용하지 않습니다.
- `local_cli`: `ollama`처럼 로컬 모델을 실행할 `command`와 `model`을 입력합니다. `api_key_env`, `base_url`은 사용하지 않습니다.

## 고용과 자리 배정

고용 단계에서는 capabilities를 입력하지 않습니다. 오피스는 CLI 명령이 `PATH`에 있는지, 또는 API 환경변수와 Base URL이 준비됐는지 확인해 직원 목록에 표시합니다.

역할은 고용 후 오피스 화면에서 각 책상을 클릭해 배정합니다. Planner, Worker, PR Reviewer, Image/Asset Worker, Secretary 책상마다 고용된 AI를 선택할 수 있습니다.

단, custom provider를 실제 `run-once` 작업 실행자로 완전히 연결하려면 provider adapter가 별도로 필요할 수 있습니다. v1에서 안정화된 worker 실행 adapter는 `claude`, `codex`, `gemini` 경로입니다.

## Empty Office Test Profile

기존 운영 환경을 건드리지 않고 AI가 하나도 고용되어 있지 않은 오피스를 테스트하려면:

```bash
bash scripts/run-empty-office.sh
```

기본 URL은 `http://127.0.0.1:8776/`입니다. 포트를 바꾸려면:

```bash
OFFICE_EMPTY_PORT=8780 bash scripts/run-empty-office.sh
```

이 프로필은 `var/office-empty-profile/` 아래에 별도 DB, 로그, provider registry를 만듭니다.

빈 오피스 모드에서는 onboarding 테스트를 위해 `claude`, `codex`, `gemini`, `ollama` 같은 built-in key를 다시 등록할 수 있습니다. 예를 들어 로컬 Claude Code CLI를 기존 worker처럼 고용하려면:

```json
{
  "key": "claude",
  "name": "Claude",
  "provider_type": "custom_cli",
  "model": "sonnet",
  "command": "claude",
  "notes": "로컬 Claude Code CLI를 worker/비서 후보로 사용"
}
```

일반 운영 모드(`OFFICE_PROVIDER_MODE=auto`)에서는 built-in provider가 기본 표시되므로 같은 key를 custom provider로 덮어쓸 수 없습니다.

## Current Limit

v1 registry는 오피스 고용/역할 배정/설정 discovery를 위한 기반입니다. 실제 `run-once` worker 실행은 아직 안정화된 built-in adapter인 `claude`, `codex`, `gemini` 경로를 사용합니다. Custom provider를 실제 작업 실행자로 쓰려면 provider adapter 레이어가 추가로 필요합니다.
