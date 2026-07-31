# Nova Agent: Architecture & Strategy

## 1. Project Vision & Goal
Nova Agent is a highly scalable, modular AI agent foundation. It is designed to evolve from a simple chatbot into an autonomous multi-tool agent capable of managing schedules, expenses, notes, and emails. The primary interface is currently Telegram, but the architecture is strictly decoupled to allow seamless integration with other platforms (Slack, Web, Discord) in the future.

## 2. Core Architectural Principles
This project strictly adheres to **Clean Architecture** and **SOLID** principles:
*   **Separation of Concerns:** The transport layer (Telegram) knows nothing about the AI logic. The AI logic knows nothing about the specific user database.
*   **Dependency Inversion:** High-level modules (Services) depend on abstractions (Interfaces/Base Classes like `AIProvider`), not concrete implementations (like `OpenAIProvider`).
*   **Fail-Safe:** Built-in fallback mechanisms (e.g., returning default greetings on failure) ensure continuous availability.

## 3. Layer Definitions
*   **Telegram Layer (`nova_agent/telegram/`):** Pure transport. Reads incoming messages and button presses, extracts payloads, passes them to services, and sends responses back. **No business logic allowed here.** Handlers describe actions as `ResponseButton`s on `AgentResponse`; only `nova_agent/telegram/keyboards.py` turns those into inline keyboards, so the services layer never imports a Telegram type.
*   **Services Layer (`nova_agent/services/`):** The "Brain" of the operation. Handles intent detection, routing, context building, and orchestrating interactions between the AI and external APIs. Dispatch is table-driven: `IntentHandlerRegistry` maps each `Intent` to an `IntentHandler` (`nova_agent/services/handlers/`), and every handler receives the same `RequestContext`, built once per request. Button presses are dispatched the same way through `CallbackHandlerRegistry` and `CallbackRouterService`, minus intent detection - the action was fixed when the button was offered. Domains that outgrow a single handler get their own package (`nova_agent/services/calendar/`: API client, state, parser, handlers).
*   **AI Layer (`nova_agent/ai/`):** Provider abstractions (OpenAI, Groq, Ollama) and prompt management. Handles tool calling/function execution.
*   **Models Layer (`nova_agent/models/`):** Domain schemas (Pydantic/Dataclasses) ensuring strict data validation across all layers.
*   **Core Layer (`nova_agent/core/`):** Application lifecycle, dependency injection (if any), logging setups, and custom exceptions.
*   **Config Layer (`nova_agent/config/`):** Typed environment variables and application settings.

## 4. Evolution of the Data Flow

### Phase 1: MVP (Current)
Simple request-response cycle without tool execution.
`Telegram Message` -> `TelegramService` -> `MessageRouterService` -> `OpenAIProvider` (Text Gen) -> `Telegram Reply`

### Phase 2: Agent Brain & Tool Calling (In Progress)
Introducing function calling for specific tasks (e.g., Calendar).
1. `Message` -> `Intent Detection` 
2. `AI Provider` determines a tool is needed (e.g., `add_calendar_event`).
3. `Agent Orchestrator` pauses AI generation, executes the local Python function in `CalendarHandler`.
4. `Agent Orchestrator` feeds the execution result back to the `AI Provider`.
5. `AI Provider` generates a natural language response based on the execution result.
6. `Telegram Reply`

### Phase 2b: Human-in-the-Loop Confirmation (Current, Calendar)
Side effects that cost the user something are confirmed before they happen.
1. `Message` -> `Intent Detection` -> `CalendarHandler`
2. The AI provider extracts a typed `EventDraft` as JSON (`StructuredAIProvider.complete_json`), with relative dates resolved against the `RequestContext` clock.
3. `GoogleCalendarService.check_availability` reports on the slot; the draft is stored in `PendingEventStore` under a one-shot `secrets` token.
4. `Telegram Reply` carries the draft plus Approve/Decline buttons.
5. The press arrives as a callback query -> `CallbackRouterService` -> `CalendarCallbackHandler`, which claims the token and either calls `create_event` or discards the draft.

The write only exists on the approved path, and the token is consumed either way,
so a stale keyboard or a double tap cannot book twice. A pending draft is bound to
the user and chat that created it, which matters in group chats where the buttons
are visible to everyone.

### Phase 3: Autonomous RAG & Memory (Future)
Introducing Vector Databases and long-term memory.
`ContextService` will retrieve user preferences and past interactions from a DB before hitting the `AI Provider`, giving the bot "memory" of previous days.

## 5. Development Roadmap & Extension Points
The current structure includes placeholders for future domains:
- [x] **Core AI Routing:** OpenAI/Groq integration.
- [x] **Intent Dispatch Registry:** `IntentHandler` protocol + registry, replacing branch-based routing.
- [x] **CalendarHandler:** Free/busy checks and event creation via the Google Calendar API, gated behind inline-keyboard approval.
- [x] **CalendarHandler:** Listing existing events and cancelling/deleting by title (HITL confirm).
- [ ] **CalendarHandler (remaining):** Rescheduling a confirmed event.
- [ ] **MemoryService:** Storing user context, preferences, and long-term facts.
- [ ] **TaskHandler:** To-do list management.
- [ ] **ExpenseHandler:** Parsing text/voice to log financial transactions.
- [ ] **EmailService:** Reading/Summarizing inboxes.

## 6. Coding Standards
*   **Type Hinting:** Mandatory for all functions and methods.
*   **Testing:** New services must include `pytest` coverage.
*   **Error Handling:** Use custom exceptions; avoid silent failures unless they are deliberate short-circuits.