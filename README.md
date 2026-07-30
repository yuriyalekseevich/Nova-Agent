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
- nova_agent/services/callbacks/
- nova_agent/services/calendar/
- nova_agent/models/
- tests/

## Requirements

- Python 3.12+
- Telegram bot token
- OpenAI API key
- Google service account JSON key (for the calendar feature)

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
- GOOGLE_CREDENTIALS_PATH=credentials/google_service_account.json
- GOOGLE_CALENDAR_ID=primary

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

Stub handlers already exist for Expense and Task intents. Calendar is implemented
(see below).

## Google Calendar

Booking runs through a human-in-the-loop confirmation, so the bot never writes to
your calendar on its own:

1. "Schedule a meeting with John tomorrow at 3 PM" is classified as
   `Intent.CREATE_EVENT` and parsed into a typed draft by the AI provider, with
   relative dates resolved against the `RequestContext` clock.
2. The slot is checked with the Google free/busy API and the draft is shown with
   Approve/Decline buttons, addressed by an unguessable one-shot token.
3. Approve creates the event; Decline discards the draft. Either way the token is
   consumed, so a second press cannot double-book.

Drafts live in memory only (`PendingEventStore`), expire after
`CALENDAR_CONFIRMATION_TTL_SECONDS`, and can only be confirmed by the user and
chat that created them.

### Setup

1. Create a Google Cloud service account, enable the Calendar API, and download
   its JSON key to the path in `GOOGLE_CREDENTIALS_PATH`.
2. A service account has no calendar of its own: share your calendar with the
   service account's e-mail address (Make changes to events), then set
   `GOOGLE_CALENDAR_ID` to that calendar's ID (`primary` works once shared).

If the credentials are missing the bot still starts and logs a warning; calendar
requests answer with a clear message while chat, expenses and tasks keep working.

### Adding another confirmation flow

Button presses use the same open-for-extension shape as intents: add a
`CallbackAction` member (nova_agent/models/callback.py), implement the
`CallbackHandler` protocol (nova_agent/services/callbacks/base.py), and register
it in `create_and_run_app`. The Telegram subscription pattern is derived from the
enum, so no transport code changes.
