# Nova Agent

Nova Agent is a scalable personal AI agent foundation with Telegram as the first channel.

For detailed information about the project strategy, data flow, and roadmap, please see docs/ARCHITECTURE.md.

## Architecture

The project follows clean boundaries so you can evolve from a bot to a full agent platform:

- telegram layer: transport only (receive/send messages)
- services layer: routing, intent detection, context building, intent handlers
- ai layer: provider abstraction + OpenAI implementation
- config layer: typed environment settings
- models layer: domain schemas
- core layer: app composition, logging, exceptions

### MVP flow

Telegram message -> TelegramService -> MessageRouterService -> IntentHandler -> AIService -> OpenAIProvider -> Telegram reply

The router never branches on intent. It detects the intent, builds a `RequestContext`
once, resolves a handler from `IntentHandlerRegistry`, and delegates.

### Agent Brain next flow

Message -> Intent Detection -> Decision -> Tool Execution -> Response

## Project structure

- nova_agent/main.py
- nova_agent/core/
- nova_agent/config/
- nova_agent/telegram/
- nova_agent/ai/
- nova_agent/services/
- nova_agent/services/handlers/
- nova_agent/models/
- tests/

## Requirements

- Python 3.12+
- Telegram bot token
- OpenAI API key

## Setup

1. Create venv and activate:

```bash
python3 -m venv .venv
source .venv/bin/activate
```

2. Install dependencies:

```bash
pip install -r requirements.txt
```

3. Configure environment:

```bash
cp .env.example .env
```

Set values in .env:

- TELEGRAM_BOT_TOKEN=...
- OPENAI_API_KEY=...

4. Run from the repository root:

```bash
python3 -m nova_agent.main
```

## Run commands (quick reference)

Use these commands from [README.md](README.md) project root:

```bash
source .venv/bin/activate
python3 -m nova_agent.main
```

## Why `npm run dev` fails

This repository is a Python project and does not include a `package.json`, so `npm` commands are not applicable.

Use Python entrypoints instead:

```bash
python3 -m nova_agent.main
```

## Run with Docker

```bash
docker compose up --build
```

## Testing

```bash
pytest
```

## Telegram responsibilities

Telegram handlers do not contain business logic. They only:

- read incoming message
- pass payload to TelegramService
- send back response

## Adding a new capability

Intent dispatch is open for extension and closed for modification, so a new
capability never requires editing the router:

1. Add a member to `Intent` (nova_agent/models/intent.py).
2. Teach `IntentDetector` to recognise it.
3. Implement a handler satisfying the `IntentHandler` protocol
   (nova_agent/services/handlers/base.py). Every handler receives the shared
   `RequestContext`, so the current timezone-aware datetime is always available.
4. Register the handler in `create_and_run_app` (nova_agent/core/app.py).

Unregistered intents fall back to the chat handler, so shipping step 1 without
step 4 degrades gracefully instead of failing.

Stub handlers already exist for Calendar, Expense and Task intents.
