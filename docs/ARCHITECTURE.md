# Nova Agent: Architecture & Strategy

## 1. Project Vision & Goal
Nova Agent is a highly scalable, modular AI agent foundation. It is designed to evolve from a simple chatbot into an autonomous multi-tool agent capable of managing schedules, expenses, notes, and emails. The primary interface is currently Telegram, but the architecture is strictly decoupled to allow seamless integration with other platforms (Slack, Web, Discord) in the future.

## 2. Core Architectural Principles
This project strictly adheres to **Clean Architecture** and **SOLID** principles:
*   **Separation of Concerns:** The transport layer (Telegram) knows nothing about the AI logic. The AI logic knows nothing about the specific user database.
*   **Dependency Inversion:** High-level modules (Services) depend on abstractions (Interfaces/Base Classes like `AIProvider`), not concrete implementations (like `OpenAIProvider`).
*   **Fail-Safe:** Built-in fallback mechanisms (e.g., returning default greetings on failure) ensure continuous availability.

## 3. Layer Definitions
*   **Telegram Layer (`nova_agent/telegram/`):** Pure transport. Reads incoming messages, extracts payloads, passes them to services, and sends responses back. **No business logic allowed here.**
*   **Services Layer (`nova_agent/services/`):** The "Brain" of the operation. Handles intent detection, routing, context building, and orchestrating interactions between the AI and external APIs. Dispatch is table-driven: `IntentHandlerRegistry` maps each `Intent` to an `IntentHandler` (`nova_agent/services/handlers/`), and every handler receives the same `RequestContext`, built once per request.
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

### Phase 3: Autonomous RAG & Memory (Future)
Introducing Vector Databases and long-term memory.
`ContextService` will retrieve user preferences and past interactions from a DB before hitting the `AI Provider`, giving the bot "memory" of previous days.

## 5. Development Roadmap & Extension Points
The current structure includes placeholders for future domains:
- [x] **Core AI Routing:** OpenAI/Groq integration.
- [x] **Intent Dispatch Registry:** `IntentHandler` protocol + registry, replacing branch-based routing.
- [ ] **CalendarHandler:** Add/remove events (via Tool Calling + Google Calendar API/Local DB).
- [ ] **MemoryService:** Storing user context, preferences, and long-term facts.
- [ ] **TaskHandler:** To-do list management.
- [ ] **ExpenseHandler:** Parsing text/voice to log financial transactions.
- [ ] **EmailService:** Reading/Summarizing inboxes.

## 6. Coding Standards
*   **Type Hinting:** Mandatory for all functions and methods.
*   **Testing:** New services must include `pytest` coverage.
*   **Error Handling:** Use custom exceptions; avoid silent failures unless they are deliberate short-circuits.