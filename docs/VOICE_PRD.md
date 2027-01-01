# Product Requirements Document (PRD)
# Voice-First Multi-Agent Operating Environment

**Document Type:** Final Product Requirements  
**Scope:** Voice Interaction, Agent Communication, Multi-Agent Meeting Environment  
**Implementation Approach:** Incremental phases  
**Technology Philosophy:** Open-source, local-first, lightweight and extensible

---

# 1. Product Vision

Transform the existing chat-based agent platform into a continuous, voice-first multi-agent operating environment.

The objective is to preserve all existing agent capabilities while fundamentally changing how users interact with the platform.

Users should be able to communicate naturally through voice, interact with the Overseer and individual Job Leaders, monitor ongoing work and participate in real-time discussions.

The platform should feel like an intelligent organisation operating alongside the user rather than a conventional chatbot interface.

The system must preserve the existing intelligence, orchestration, tools, memory, execution capabilities and conversation history.

# 2. Existing Architecture and Constraints

The existing platform already contains:

- An Overseer with a dedicated conversational interface.
- Overseer autonomous task execution.
- Job creation and delegation.
- Job Leaders responsible for managing individual jobs.
- Worker agents responsible for specialised execution.
- Agent orchestration and communication.
- Existing chat functionality.
- Existing memory and tool infrastructure.

These capabilities must be preserved.

The new development should extend the existing platform rather than replace its underlying agent architecture.

---

# PHASE 1: CONTINUOUS VOICE-FIRST ASSISTANT

## 3. Objective

Transform the existing text-based conversational experience into a continuous voice-based experience.

Voice and text must operate as two interaction modes of the same conversation.

The assistant should remain conversationally available without requiring users to type messages or repeatedly press microphone buttons.

## 3.1 Continuous Voice Interaction

Implement continuous microphone-based interaction.

Requirements:

1. Users can activate voice mode.
2. The assistant continuously listens while voice mode is active.
3. Speech detection happens automatically.
4. The system recognises when the user finishes speaking.
5. Speech is converted into text.
6. The transcribed message is sent to the existing conversation backend.
7. The existing assistant processes the request.
8. The generated response is displayed in chat.
9. The response is simultaneously spoken through TTS.
10. The assistant automatically returns to listening.

The user should not need to manually activate the microphone for every message.

Support natural conversational pauses without prematurely terminating speech input.

## 3.2 Speech Interruption (Barge-in)

The user must be able to interrupt the assistant while it is speaking.

Expected behaviour:

- Detect new user speech during assistant playback.
- Immediately stop the current audio playback.
- Cancel or suspend the existing speech generation where possible.
- Capture the new user instruction.
- Send the instruction to the existing conversation backend.
- Continue the conversation using the updated context.

The assistant must not force users to wait until it finishes speaking.

## 3.3 Background Chat Synchronisation

The existing chat interface must remain the permanent visual record of conversations.

Every voice interaction must automatically appear in chat.

User speech:
- Transcribed into text.
- Displayed as a user message.
- Stored in conversation history.

Assistant response:
- Displayed as an assistant message.
- Spoken through TTS.
- Stored in conversation history.

Requirements:

- Preserve message ordering.
- Preserve timestamps.
- Identify the speaker.
- Maintain conversation context.
- Avoid duplicate messages.
- Support historical conversations.
- Support text and voice switching at any point.

Voice and text must never create separate conversational histories.

## 3.4 Unified Conversation Context

The following must remain consistent between voice and text:

- Conversation history.
- Agent memory.
- User context.
- Tool execution.
- File attachments.
- Job information.
- Agent delegation.
- Conversation state.

Switching from voice to text must not reset the conversation.

Switching from text to voice must continue the same conversation.

---

## 4. Persistent Desktop Voice Presence

### Objective

Allow users to communicate with the assistant even when the main application is minimised.

### Requirements

Introduce a small floating desktop assistant widget.

The widget must:

- Remain accessible when the main application is minimised.
- Maintain voice interaction while the main window is hidden.
- Display current listening status.
- Display speaking status.
- Display processing status.
- Provide microphone mute.
- Provide pause and resume controls.
- Provide access to the main application.
- Provide access to the current conversation.
- Support application shutdown.

The application should optionally support launching the voice service at Windows startup with user consent.

Minimising the application must not terminate the voice session.

### Widget States

- Idle.
- Listening.
- Processing.
- Speaking.
- Interrupted.
- Paused.
- Error.

Provide clear visual feedback for every state.

---

# PHASE 2: AGENT IDENTITY AND VOICE INFRASTRUCTURE

## 5. Objective

Introduce a central voice infrastructure that can be shared by the Overseer, Job Leaders and other agents.

Voice must be independent of agent identity and agent execution.

Any agent should be able to use an assigned voice without requiring a separate TTS implementation.

## 5.1 Agent Identity

Every Job Leader must have a persistent identity.

An identity must contain:

- Unique agent ID.
- Display name.
- Role.
- Description.
- Personality.
- Communication style.
- Avatar.
- Voice assignment.
- Speaking preferences.
- Memory configuration.
- Permissions.

Changing a voice must not change the agent's identity, history or responsibilities.

## 5.2 Voice Assignment

Support four voice assignment methods.

**Manual Assignment**

Users select a voice from the available voice library.

**Random Assignment**

The platform automatically selects an available voice.

The selected voice must remain assigned until explicitly changed.

**AI Voice Generation**

Users provide a natural-language description of the desired voice.

Example:

"Professional male voice, neutral American accent, calm, confident and conversational."

The platform generates a voice profile.

**Voice Cloning**

Allow authorised voice cloning from reference recordings, subject to appropriate consent and licensing.

## 5.3 Voice Registry

Create a central Voice Identity Registry.

Responsibilities:

- Store voice profiles.
- Store voice metadata.
- Manage voice assignments.
- Support voice previews.
- Generate new voices.
- Support random assignment.
- Support voice cloning.
- Update existing profiles.
- Maintain voice versions.
- Remove obsolete voices.

The registry must support a large voice library, including thousands of generated profiles.

Voice profiles must be reusable across agents.

## 5.4 Agent Voice Configuration

Users must be able to configure:

- Voice identity.
- Accent.
- Speaking speed.
- Pitch.
- Speaking style.
- Emotional expression where supported.
- Voice engine.
- Voice model.

Voice configuration must be independent of the agent's underlying LLM.

---

# PHASE 3: OVERSEER AND JOB LEADER CONVERSATIONAL WORKSPACES

## 6. Objective

Preserve the existing Overseer chat and introduce dedicated conversational workspaces for individual Job Leaders.

The platform must support two levels of direct user communication.

## 6.1 Overseer Workspace

The existing Overseer interface remains the primary global assistant interface.

The Overseer must retain its existing responsibilities:

- Direct user communication.
- Independent task execution.
- Job creation.
- Job delegation.
- Job Leader assignment.
- Global orchestration.
- Monitoring active jobs.
- Receiving Job Leader updates.
- Cross-job coordination.
- Global progress reporting.

The Overseer must support both text and continuous voice.

No existing Overseer capabilities should be removed.

## 6.2 Job Leader Workspaces

Every Job Leader must receive a dedicated conversational workspace.

Users must be able to open a specific Job Leader and communicate directly with it.

The Job Leader workspace must contain:

1. Dedicated conversation interface.
2. Voice interaction.
3. Text interaction.
4. Job details.
5. Assigned workers.
6. Task execution status.
7. Task dependencies.
8. Agent activity.
9. Communication history.
10. Deliverables.
11. Errors and pending approvals.

### Direct Job Leader Communication

Users should be able to:

- Ask for progress updates.
- Discuss job requirements.
- Provide additional instructions.
- Modify ongoing work.
- Assign additional tasks.
- Pause execution.
- Resume execution.
- Cancel execution.
- Request explanations.
- Review outputs.

The Job Leader must remain responsible for coordinating its workers while communicating with the user.

## 6.3 Independent Conversation Context

The Overseer and each Job Leader must maintain their respective conversation histories.

The Overseer has global organisational context.

Each Job Leader has job-specific conversational context.

The appropriate job information must be accessible without unnecessarily mixing unrelated job conversations.

---

# PHASE 4: MEETING-STYLE MULTI-AGENT INTERFACE

## 7. Objective

Transform the conventional agent listing interface into a meeting-style environment.

The user should experience the Overseer and Job Leaders as identifiable participants in a virtual meeting.

This is not simply a visual dashboard.

It is an interactive communication environment.

## 7.1 Main Meeting Interface

The main meeting should display:

- User.
- Overseer.
- Active Job Leaders.

Every participant must have:

- Name.
- Avatar.
- Role.
- Assigned voice.
- Current status.
- Listening indicator.
- Speaking indicator.
- Activity indicator.

The meeting interface should support continuous voice and text.

## 7.2 Participant Hierarchy

Only the following participants should participate directly in the main meeting by default:

1. User.
2. Overseer.
3. Job Leaders.

Worker agents must not automatically join the main meeting.

Workers execute their responsibilities behind the scenes and communicate through their respective Job Leaders.

## 7.3 Individual Job Leader Workspace

Selecting a Job Leader should open its dedicated workspace.

The workspace should provide:

- Job Leader identity.
- Dedicated chat.
- Voice communication.
- Worker list.
- Task progress.
- Active execution.
- Communication history.
- Deliverables.
- Job-specific activity.

Users should be able to communicate with the selected Job Leader without disturbing other active jobs.

## 7.4 Individual Worker Inspection

Users should be able to inspect individual workers within a Job Leader workspace.

The inspection interface should show:

- Agent identity.
- Assigned task.
- Current status.
- Execution history.
- Messages.
- Tool activity.
- Results.
- Errors.

Workers should not automatically become main meeting participants.

Direct worker interaction, if supported, must be routed through the authorised Job Leader.

---

# PHASE 5: AGENT COORDINATION AND COMMUNICATION GOVERNANCE

## 8. Objective

Establish structured communication between the Overseer, Job Leaders and workers.

Agents must not interrupt one another or create uncontrolled communication.

## 8.1 Communication Hierarchy

The communication hierarchy must follow:

USER
  |
OVERSEER
  |
JOB LEADERS
  |
WORKERS

The hierarchy must support bidirectional communication.

### Communication responsibilities

**Overseer:**
- Communicates with the user.
- Delegates jobs.
- Communicates with Job Leaders.
- Receives updates.
- Coordinates across jobs.

**Job Leaders:**
- Communicate with the user through dedicated workspaces.
- Communicate with the Overseer.
- Assign tasks to workers.
- Receive worker updates.
- Coordinate worker execution.
- Consolidate results.

**Workers:**
- Execute specialised tasks.
- Report progress to their Job Leader.
- Request information.
- Exchange task-specific information through authorised channels.
- Report failures and completion.

## 8.2 Speaker Arbitration System

Implement a central Speaker Arbitration Controller.

This must be a runtime service, not an LLM-based agent.

Its responsibilities:

- Maintain a single active audible speaker.
- Prevent overlapping audio.
- Prioritise user speech.
- Manage speaking queues.
- Manage agent handoffs.
- Handle interruptions.
- Prevent duplicate speech.
- Support notification priorities.

Workers must never automatically speak in the main meeting.

Job Leaders must not interrupt an active user conversation.

Agents should continue working in the background while waiting for permission to communicate.

## 8.3 Communication Routing

Messages must be routed according to conversation context and the intended recipient.

Examples:

"Overseer, create a new job."

Route to the Overseer.

"Alexander, give me an update."

Route to Alexander's Job Leader conversation.

"Research Leader, explain the latest findings."

Route to the Research Job Leader.

The system should also support selecting participants directly through the UI.

## 8.4 Cross-Job Coordination

Job Leaders should be able to coordinate with other Job Leaders when a task requires information or dependencies across jobs.

Such communication should be controlled through the Overseer or an authorised coordination mechanism.

Workers must not automatically broadcast messages across unrelated jobs.

---

# PHASE 6: LIVE JOB MODIFICATION AND REAL-TIME UPDATES

## 9. Objective

Allow users to interact with Job Leaders while their workers are actively executing tasks.

The user must not need to stop or restart an entire job to change requirements.

## 9.1 Live Job Modification

Example:

User:

"Alexander, change the authentication system to OAuth."

Expected behaviour:

1. Job Leader receives the instruction.
2. Evaluates the impact.
3. Identifies affected tasks.
4. Updates the execution plan.
5. Notifies affected workers.
6. Cancels obsolete tasks where appropriate.
7. Reassigns work.
8. Continues execution.
9. Reports progress.

Execution plans must support versioning.

Changes must not silently invalidate already completed work.

## 9.2 Real-Time Progress Updates

Workers report updates to their Job Leader.

Job Leaders report relevant updates to the Overseer.

The Overseer communicates important updates to the user.

Updates should be available through:

- Meeting interface.
- Job Leader workspace.
- Activity feed.
- Chat messages.
- Voice notifications.

## 9.3 Notification Priorities

Introduce three notification priorities.

**Informational:**
Visible in activity feeds without interrupting the user.

**Important:**
Displayed as a notification and optionally queued for spoken delivery.

**Critical:**
Escalated according to configured priority and user-interruption policies.

The system must avoid excessive notifications.

---

# PHASE 7: MEETING HISTORY AND CONVERSATION RECORDS

## 10. Objective

Every interaction must be recorded and accessible.

Requirements:

- Record user messages.
- Record Overseer responses.
- Record Job Leader responses.
- Maintain speaker identity.
- Maintain timestamps.
- Maintain conversation history.
- Record agent communication events.
- Record task changes.
- Record decisions.
- Record approvals.
- Maintain deliverables.

Users must be able to revisit previous conversations and understand how decisions were made.

Audio recording must remain optional and subject to user-configured retention.

Text transcripts should be the primary permanent conversation record.

---

# 11. TECHNOLOGY REQUIREMENTS

The following open-source technologies are approved candidates for implementation.

## Speech-to-Text

**Sherpa-ONNX**
- Streaming speech recognition.
- Local execution.
- Windows support.
- Low-latency transcription.

**Faster-Whisper**
- Accurate transcription.
- Final transcript refinement.
- CPU and GPU inference.

## Voice Detection

**Silero VAD**
- Speech detection.
- Silence detection.
- Continuous listening support.

**openWakeWord**
- Optional wake-word detection.
- Use appropriately licensed models for commercial distribution.

## Text-to-Speech

**Kokoro 82M**
- Lightweight speech generation.
- Fast everyday responses.
- Multiple available voices.

**Qwen3-TTS**
- Expressive speech.
- Voice design.
- Voice cloning.
- Streaming generation.

## Infrastructure

- WebSocket for real-time communication.
- Existing agent backend for orchestration.
- Existing database for persistence.
- Central Voice Registry.
- Central Speaker Arbitration Controller.
- Existing memory and tool infrastructure.

No paid cloud speech APIs should be required.

All audio processing should default to local execution.

---

# 12. PERFORMANCE REQUIREMENTS

Initial engineering targets:

| Metric | Target |
|---|---:|
| Streaming transcription updates | <500 ms |
| Final transcript | <1.5 seconds |
| First TTS audio | <1.5 seconds |
| Audio interruption | <200 ms |
| Voice/chat synchronisation | <300 ms |
| Audible simultaneous speakers | 1 |
| Active Job Leader conversations | At least 3 |

These are target measurements under defined hardware and workload conditions, not guaranteed model performance.

Speech recognition accuracy must be measured using Word Error Rate and a representative English test dataset.

---

# 13. SECURITY AND PRIVACY

Mandatory requirements:

- Explicit microphone permission.
- Clear listening indicator.
- Global microphone mute.
- Pause and resume.
- No hidden recording.
- Configurable audio retention.
- Local processing by default.
- Secure communication channels.
- Agent-specific permissions.
- Job-level context isolation.
- Authorised voice cloning.
- User-controlled deletion of audio and transcripts.

---

# 14. FINAL ACCEPTANCE CRITERIA

The implementation will be considered successful when all of the following work:

1. User can continuously communicate with the Overseer through voice.
2. Voice messages automatically appear in existing chat.
3. Assistant responses appear in chat and are spoken aloud.
4. User can interrupt the assistant naturally.
5. Voice interaction continues when the main application is minimised.
6. Desktop widget displays microphone and interaction states.
7. Every Job Leader has a persistent identity and name.
8. Every Job Leader has an independently configurable voice.
9. Users can manually, randomly or generatively assign voices.
10. Users can change voices without changing agent identity.
11. Existing Overseer functionality remains intact.
12. Every Job Leader has an individual conversational workspace.
13. Users can communicate directly with individual Job Leaders.
14. Voice routing recognises the intended participant.
15. Main meeting displays the Overseer and Job Leaders.
16. Workers do not automatically participate in meetings.
17. Agents cannot interrupt one another through uncontrolled audio.
18. Worker communication is coordinated through authorised channels.
19. Job Leaders can coordinate workers independently.
20. Overseer can coordinate multiple Job Leaders.
21. Users can modify running jobs through conversation.
22. Agents can continue execution while users communicate with Job Leaders.
23. Progress updates are visible and appropriately prioritised.
24. Conversation history and agent activity are preserved.
25. Existing agent memory, tools and orchestration continue working.

---

# 15. Implementation Principles

The development team must follow these principles:

1. Preserve the existing agent architecture.
2. Do not rebuild the Overseer.
3. Do not introduce separate conversational backends for voice and text.
4. Keep voice infrastructure independent of agent intelligence.
5. Keep agent identity independent of TTS implementation.
6. Do not make every worker a meeting participant.
7. Do not allow uncontrolled agent communication.
8. Do not allow simultaneous audible agent responses.
9. Do not interrupt running jobs unnecessarily.
10. Keep the architecture modular so individual speech models and services can be replaced.

# FINAL PRODUCT DEFINITION

The finished product should provide a continuous, voice-first multi-agent workspace.

Users can communicate naturally with the Overseer, open individual Job Leader workspaces, discuss ongoing work, modify requirements and receive updates.

The Overseer manages the overall environment.

Job Leaders manage individual jobs and coordinate their workers.

Workers execute tasks behind the scenes.

The meeting interface represents the user, Overseer and Job Leaders as identifiable participants with individual voices.

All voice interactions remain synchronised with the existing chat experience.

The result should feel like managing an intelligent organisation through natural conversation.
