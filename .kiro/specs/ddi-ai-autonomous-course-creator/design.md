# Design Document: DDI-Ai Autonomous Course Creator

## Overview

DDI-Ai is a fully autonomous agent system that transforms a single program name (e.g., "Docker") into a complete, production-ready course series with video lessons narrated in cloned lecturer voices, interactive exercises, hands-on sandboxes, and quality-verified content.

**Core Innovation:** An orchestrator agent delegates to specialist sub-agents (researcher, curriculum architect, scriptwriter, voice producer, video renderer, sandbox builder) that work in parallel, following specifications and passing quality gates before delivery.

**Key Capabilities:**
- Zero-prompt course generation from program name → publishable series
- Real voice cloning with consent verification and quality checks
- Real screen captures of actual command execution (not mocked)
- Ephemeral sandboxes for student practice with automated validation
- Multi-domain support (tech, trades, finance, health, language) without code changes
- Resumable workflow with crash recovery and incremental regeneration

---

## Quick Start Guide: Zero to Working Demo

### Prerequisites
- **Docker Desktop** 4.20+ with Docker Compose V2
- **Node.js** 20+ and **Python** 3.11+
- **Git** and **curl**
- 16GB RAM minimum (32GB recommended)
- API keys (see `.env.example` for required services)

### First Run: Complete Walkthrough

```bash
# 1. Clone and setup
git clone https://github.com/desert-diamond-inc/ddi-ai.git
cd ddi-ai
cp .env.example .env

# 2. Edit .env with your API keys
# REQUIRED for demo:
#   - OPENAI_API_KEY or ANTHROPIC_API_KEY (for orchestrator LLM)
#   - ELEVENLABS_API_KEY or CARTESIA_API_KEY (for voice synthesis)
# OPTIONAL for full features:
#   - REPLICATE_API_KEY (for image generation)
#   - BROWSERLESS_KEY (for web scraping)

# 3. Start all services with Docker Compose
docker compose up -d

# Wait ~60 seconds for all services to initialize
docker compose logs -f orchestrator  # Watch startup logs

# 4. Check service health
curl http://localhost:8080/health
# Expected: {"status":"ready","services":["orchestrator","voice","video","rag","sandbox"]}

# 5. Run your first course generation (CLI mode)
docker compose exec orchestrator python -m ddi_ai.cli generate \
  --program "Git Basics" \
  --mode review \
  --voice-profile demo-voice

# This will:
# - Research Git
# - Generate curriculum (3 seasons, 12 lessons)
# - Create specifications (requirements.md, design.md, tasks.md)
# - PAUSE for your approval
# - Generate scripts, synthesize narration, render videos
# - Create sandboxes and validators
# - Run quality gates
# - Output to ./output/git-basics/

# 6. Open the web UI
open http://localhost:3000

# Upload a voice sample (3-5 min) or use the built-in demo voice
# Then submit "Docker Fundamentals" in the course creator form

# 7. Monitor progress
docker compose logs -f orchestrator voice-engine video-pipeline

# 8. View generated course
open http://localhost:3000/courses/docker-fundamentals
```

**Expected Output Structure:**
```
output/docker-fundamentals/
├── course.json                      # Course metadata
├── curriculum.json                  # Seasons and lesson structure
├── scripts/
│   ├── s01e01-what-is-docker.md
│   ├── s01e02-containers-vs-vms.md
│   └── ...
├── videos/
│   ├── s01e01-what-is-docker.mp4
│   └── ...
├── audio/
│   ├── s01e01-narration.wav
│   └── ...
├── thumbnails/
│   ├── s01e01-thumb.png
│   └── ...
├── sandboxes/
│   ├── s01e01-sandbox-spec.json
│   └── validators/
│       └── s01e01-validator.sh
├── quizzes/
│   └── s01-quiz.json
└── reports/
    ├── quality-gates.json
    └── generation-log.jsonl
```

---

## Architecture

### System Architecture Diagram

```mermaid
graph TB
    subgraph "Client Layer"
        CLI[CLI Interface]
        WebUI[Web UI]
        API[REST API]
    end

    subgraph "Orchestration Layer"
        Orchestrator[Orchestrator Agent]
        TaskQueue[Task Queue - Celery]
        StateStore[State Store - Redis]
    end

    subgraph "Specialist Agents"
        Researcher[Researcher]
        CurriculumArch[Curriculum Architect]
        Scriptwriter[Scriptwriter]
        DemoEngineer[Demo Engineer]
        VoiceProducer[Voice Producer]
        VideoProducer[Video Producer]
        ThumbnailDesigner[Thumbnail Designer]
        InteractiveDesigner[Interactive Designer]
        AssessmentDesigner[Assessment Designer]
        SandboxBuilder[Sandbox Builder]
        QACritic[QA Critic]
        Publisher[Publisher]
    end

    subgraph "Core Services"
        VoiceEngine[Voice Engine]
        VideoPipeline[Video Pipeline]
        SandboxManager[Sandbox Manager]
        RAGStore[RAG Store]
    end

    subgraph "External Services"
        LLM[LLM APIs<br/>OpenAI/Anthropic]
        TTS[TTS Providers<br/>ElevenLabs/Cartesia/XTTS]
        ImageGen[Image Gen<br/>Replicate/DALL-E]
        BrowserAuto[Browser Automation<br/>Playwright]
    end

    subgraph "Data Layer"
        PostgreSQL[(PostgreSQL<br/>pgvector)]
        S3[S3/MinIO<br/>Asset Storage]
        FileSystem[File System<br/>Course Output]
    end

    CLI --> Orchestrator
    WebUI --> Orchestrator
    API --> Orchestrator

    Orchestrator --> TaskQueue
    Orchestrator --> StateStore
    TaskQueue --> Researcher
    TaskQueue --> CurriculumArch
    TaskQueue --> Scriptwriter
    TaskQueue --> DemoEngineer
    TaskQueue --> VoiceProducer
    TaskQueue --> VideoProducer
    TaskQueue --> ThumbnailDesigner
    TaskQueue --> InteractiveDesigner
    TaskQueue --> AssessmentDesigner
    TaskQueue --> SandboxBuilder
    TaskQueue --> QACritic
    TaskQueue --> Publisher

    Researcher --> RAGStore
    Scriptwriter --> RAGStore
    VoiceProducer --> VoiceEngine
    VideoProducer --> VideoPipeline
    SandboxBuilder --> SandboxManager

    VoiceEngine --> TTS
    VideoPipeline --> BrowserAuto
    Researcher --> BrowserAuto
    ThumbnailDesigner --> ImageGen
    DemoEngineer --> SandboxManager

    Orchestrator --> LLM
    Researcher --> LLM
    CurriculumArch --> LLM
    Scriptwriter --> LLM

    RAGStore --> PostgreSQL
    VoiceEngine --> S3
    VideoPipeline --> S3
    Publisher --> S3
    Orchestrator --> FileSystem
```

### Data Flow: Input → Output

```mermaid
sequenceDiagram
    participant User
    participant Orchestrator
    participant Researcher
    participant CurrArchitect
    participant Scriptwriter
    participant VoiceEngine
    participant VideoPipeline
    participant SandboxMgr
    participant QA
    participant Publisher

    User->>Orchestrator: "Docker" + voice profile
    
    Note over Orchestrator: UNDERSTAND Phase
    Orchestrator->>Researcher: Research "Docker"
    Researcher->>Researcher: Web search + docs
    Researcher-->>Orchestrator: Topic map + citations
    
    Note over Orchestrator: SCOPE CHECK Phase
    Orchestrator->>Orchestrator: Detect ambiguity
    Orchestrator->>User: "Docker Engine or Docker Compose?"
    User->>Orchestrator: "Docker Engine"
    
    Note over Orchestrator: VOICE CHECK Phase
    Orchestrator->>VoiceEngine: Verify voice profile
    VoiceEngine-->>Orchestrator: Voice active + consent valid
    
    Note over Orchestrator: SPEC Phase
    Orchestrator->>CurrArchitect: Generate curriculum
    CurrArchitect-->>Orchestrator: 3 seasons, 12 lessons
    Orchestrator->>Orchestrator: Generate requirements.md, design.md, tasks.md
    Orchestrator->>User: Present spec for approval
    User->>Orchestrator: Approve
    
    Note over Orchestrator: EXECUTE Phase (parallel)
    par Scriptwriting
        Orchestrator->>Scriptwriter: Generate scripts
        Scriptwriter-->>Orchestrator: 12 lesson scripts
    and Voice Synthesis
        Orchestrator->>VoiceEngine: Synthesize narration
        VoiceEngine-->>Orchestrator: 12 audio files
    and Sandbox Creation
        Orchestrator->>SandboxMgr: Build sandboxes + validators
        SandboxMgr-->>Orchestrator: 12 sandbox specs
    end
    
    Orchestrator->>VideoPipeline: Render videos
    VideoPipeline->>SandboxMgr: Execute commands for screen capture
    SandboxMgr-->>VideoPipeline: Real terminal output
    VideoPipeline-->>Orchestrator: 12 MP4 files
    
    Note over Orchestrator: VERIFY Phase
    Orchestrator->>QA: Run quality gates
    QA->>QA: Check coverage, accuracy, voice fidelity
    QA-->>Orchestrator: All gates passed
    
    Note over Orchestrator: DELIVER Phase
    Orchestrator->>Publisher: Package and publish
    Publisher->>Publisher: Generate landing page
    Publisher-->>Orchestrator: Course published
    Orchestrator->>User: ✓ Course ready at /courses/docker
```

---

## Components and Interfaces

### 1. Orchestrator

**Responsibility:** Main agent that executes the 7-phase loop and delegates to specialists.

**Tech Stack:**
- **Language:** Python 3.11+
- **Framework:** LangGraph for agent workflow
- **LLM Client:** LiteLLM (unified API for OpenAI, Anthropic, Azure, etc.)
- **Task Queue:** Celery with Redis backend
- **State Persistence:** Redis for active state, PostgreSQL for completed runs

**Key Interfaces:**

```python
# ddi_ai/orchestrator/agent.py
class OrchestratorAgent:
    def generate_course(
        self,
        program: str,
        level: Literal["beginner", "intermediate", "advanced"] = "beginner",
        language: str = "en",
        voice_profile_id: str | None = None,
        mode: Literal["auto", "review", "plan"] = "review",
        resume_from: str | None = None
    ) -> CourseGenerationResult:
        """
        Execute the full agentic loop:
        UNDERSTAND → SCOPE CHECK → VOICE CHECK → SPEC → EXECUTE → VERIFY → DELIVER
        
        Args:
            program: Program name (e.g., "Docker")
            level: Target difficulty level
            language: ISO language code
            voice_profile_id: Voice to use for narration
            mode: auto (no approval), review (approval at gates), plan (spec only)
            resume_from: Phase to resume from after crash
            
        Returns:
            CourseGenerationResult with output_dir, course_json, and quality report
        """
        pass
```

**Configuration:**
```yaml
# config/orchestrator.yaml
orchestrator:
  llm:
    provider: openai  # or anthropic, azure, vertex
    model: gpt-4-turbo-2024-04-09
    temperature: 0.7
    max_tokens: 4096
  
  phases:
    understand:
      max_search_queries: 10
      required_sources: 3
    scope_check:
      max_clarifying_questions: 1
    spec:
      auto_approve: false  # Set true for auto mode
    execute:
      parallel_tasks: 4
      timeout_per_task: 3600  # 1 hour
    verify:
      required_gates: [coverage, accuracy, voice_fidelity, accessibility]
  
  resume:
    checkpoint_frequency: 300  # Save state every 5 min
    max_retries: 3
```

---

### 2. Voice Studio (Web UI)

**Responsibility:** Voice enrollment, profile management, course preview.

**Tech Stack:**
- **Frontend:** React 18 + TypeScript + TailwindCSS
- **State Management:** Zustand
- **Audio Capture:** Web Audio API + MediaRecorder
- **Backend API:** FastAPI (Python)

**Key Features:**

1. **Microphone Enrollment:**
   - Device selection
   - Live level meter with noise/clipping warnings
   - 10-15 recording prompts with retry
   - Real-time quality score display
   - Consent form with digital signature

2. **Upload Enrollment:**
   - Drag-drop or file picker
   - Accepts WAV, MP3, M4A, FLAC, OGG, MP4 (audio track)
   - Processing pipeline: decode → denoise → diarization → VAD → clip
   - Clip review and approval before training

3. **Voice Preview:**
   - Text input → synthesize → play
   - A/B comparison with original enrollment audio

**API Endpoints:**

```python
# ddi_ai/voice_studio/api.py
from fastapi import FastAPI, UploadFile, WebSocket

app = FastAPI()

@app.post("/api/voice/enroll/microphone")
async def enroll_microphone(
    user_id: str,
    profile_name: str,
    audio_chunks: list[UploadFile],
    consent_signature: str
) -> VoiceProfileResponse:
    """Process microphone enrollment"""
    pass

@app.post("/api/voice/enroll/upload")
async def enroll_upload(
    user_id: str,
    profile_name: str,
    audio_file: UploadFile,
    consent_signature: str
) -> VoiceProfileResponse:
    """Process uploaded audio"""
    pass

@app.post("/api/voice/preview")
async def preview_voice(
    profile_id: str,
    text: str
) -> StreamingResponse:
    """Synthesize text in cloned voice"""
    pass

@app.websocket("/ws/voice/enroll")
async def enroll_websocket(websocket: WebSocket):
    """Live enrollment with real-time feedback"""
    pass
```

---

### 3. Voice Engine

**Responsibility:** Voice cloning, synthesis, quality verification.

**Tech Stack:**
- **Language:** Python 3.11+
- **Audio Processing:** librosa, soundfile, pydub, noisereduce
- **ASR:** faster-whisper (local) or Deepgram API
- **Diarization:** pyannote.audio
- **Voice Similarity:** resemblyzer (speaker embeddings) or ECAPA-TDNN
- **TTS Providers:** Pluggable adapters

**Provider Architecture:**

```python
# ddi_ai/voice_engine/providers/base.py
from abc import ABC, abstractmethod

class VoiceProvider(ABC):
    @abstractmethod
    async def clone_voice(
        self,
        audio_files: list[Path],
        profile_name: str,
        mode: Literal["instant", "high_fidelity"] = "instant"
    ) -> str:
        """Clone voice and return profile ID"""
        pass
    
    @abstractmethod
    async def synthesize(
        self,
        text: str,
        voice_id: str,
        output_path: Path,
        ssml_controls: dict | None = None
    ) -> SynthesisResult:
        """Synthesize text to audio"""
        pass
    
    @abstractmethod
    async def synthesize_streaming(
        self,
        text: str,
        voice_id: str
    ) -> AsyncIterator[bytes]:
        """Stream audio chunks for real-time playback"""
        pass
```

**Built-in Providers:**

```python
# ddi_ai/voice_engine/providers/elevenlabs.py
class ElevenLabsProvider(VoiceProvider):
    """Hosted provider with instant clone"""
    pass

# ddi_ai/voice_engine/providers/xtts.py
class XTTSProvider(VoiceProvider):
    """Self-hosted Coqui XTTS-v2 with GPU acceleration"""
    pass

# ddi_ai/voice_engine/providers/f5tts.py
class F5TTSProvider(VoiceProvider):
    """Self-hosted F5-TTS for high-quality, zero-shot cloning"""
    pass
```

**Quality Verification Pipeline:**

```python
# ddi_ai/voice_engine/quality.py
class VoiceQualityChecker:
    async def verify_synthesis(
        self,
        audio_path: Path,
        script_text: str,
        reference_embedding: np.ndarray
    ) -> QualityReport:
        """
        Run all quality checks:
        1. Speaker similarity (cosine ≥ 0.80)
        2. WER (≤ 3%)
        3. Artifact detection (clicks, glitches, truncations)
        4. Loudness normalization (-16 LUFS ±1)
        
        Returns QualityReport with pass/fail and recommendations
        """
        pass
```

**Configuration:**

```yaml
# config/voice_engine.yaml
voice_engine:
  provider: elevenlabs  # or xtts, f5tts, cartesia, playht
  
  elevenlabs:
    api_key: ${ELEVENLABS_API_KEY}
    model: eleven_turbo_v2_5
    stability: 0.5
    similarity_boost: 0.75
  
  xtts:
    model_path: models/xtts-v2
    device: cuda
    compute_type: float16
  
  quality:
    min_speaker_similarity: 0.80
    max_wer: 0.03
    target_lufs: -16
    artifact_detection: true
    auto_retry: true
    max_retries: 3
  
  preprocessing:
    denoise: true
    dereverb: true
    normalize_loudness: true
    vad_threshold: 0.5
    diarization: true
```

---

### 4. Curriculum Engine

**Responsibility:** Topic decomposition, prerequisite ordering, lesson planning.

**Tech Stack:**
- **Language:** Python 3.11+
- **Knowledge Graph:** NetworkX for prerequisite DAG
- **LLM:** GPT-4 or Claude for curriculum generation

**Core Algorithm:**

```python
# ddi_ai/curriculum/engine.py
class CurriculumEngine:
    async def generate_curriculum(
        self,
        program: str,
        topic_map: dict,
        level: str,
        target_hours: int = 10
    ) -> Curriculum:
        """
        Backward design:
        1. Define end goal (capstone project)
        2. Identify prerequisites
        3. Decompose into seasons (4-8 lessons each)
        4. Order by dependency (topological sort)
        5. Allocate time per lesson (5-15 min)
        6. Generate learning outcomes
        7. Create quiz and practice items
        
        Returns Curriculum with seasons, lessons, outcomes
        """
        pass
    
    def validate_prerequisites(self, curriculum: Curriculum) -> list[str]:
        """Check that no lesson references concepts not yet taught"""
        pass
```

**Output Format:**

```json
// curriculum.json
{
  "program": "Docker",
  "level": "beginner",
  "total_hours": 8.5,
  "seasons": [
    {
      "id": "s01",
      "title": "Docker Fundamentals",
      "lessons": [
        {
          "id": "s01e01",
          "title": "What is Docker?",
          "duration_minutes": 8,
          "learning_outcomes": [
            "Define containerization and its benefits",
            "Explain how Docker differs from virtual machines"
          ],
          "prerequisites": [],
          "practice_tasks": ["Install Docker", "Run hello-world container"]
        }
      ],
      "quiz": {
        "questions": 10,
        "pass_threshold": 0.8
      },
      "project": {
        "title": "Deploy a Multi-Container App",
        "estimated_hours": 2
      }
    }
  ],
  "capstone": {
    "title": "Build a CI/CD Pipeline with Docker",
    "estimated_hours": 4
  }
}
```

---

### 5. Video Pipeline

**Responsibility:** MP4 rendering with real screen captures, narration, captions.

**Tech Stack:**
- **Rendering:** Remotion (React/TypeScript) for slides, MoviePy for composition
- **Screen Capture:** Playwright for browser, asciinema + ttyd for terminal
- **Video Encoding:** FFmpeg with H.264 (libx264)
- **Captions:** faster-whisper for ASR, FFmpeg for burn-in

**Rendering Modes:**

1. **Screen Capture Mode** (for technical demos):
   - Execute real commands in sandbox
   - Capture terminal with asciinema
   - Capture browser with Playwright video recording
   - Synchronize with narration timeline

2. **Slide Mode** (for concept explanations):
   - Render React components with Remotion
   - Animate code highlights, diagrams, callouts
   - Apply brand kit styling

3. **Hybrid Mode** (most lessons):
   - Intro slide → screen capture → outro slide

**Pipeline Flow:**

```python
# ddi_ai/video_pipeline/renderer.py
class VideoRenderer:
    async def render_lesson(
        self,
        lesson_id: str,
        script: LessonScript,
        narration_audio: Path,
        sandbox_spec: SandboxSpec
    ) -> Path:
        """
        1. Parse script into shot list
        2. For each shot:
           - If screen_capture: execute in sandbox, capture output
           - If slide: render with Remotion
           - If avatar: call generative video API (if available)
        3. Composite shots with narration
        4. Add captions, chapter markers, background music
        5. Normalize loudness
        6. Encode to MP4 (1080p, H.264, AAC)
        7. Generate HLS stream
        
        Returns path to rendered MP4
        """
        pass
```

**Shot List Format:**

```json
// s01e01-shots.json
{
  "lesson_id": "s01e01",
  "shots": [
    {
      "id": "shot_01",
      "type": "slide",
      "template": "title_card",
      "data": {
        "title": "What is Docker?",
        "season": "Season 1: Fundamentals"
      },
      "duration": 3.0
    },
    {
      "id": "shot_02",
      "type": "screen_capture",
      "mode": "terminal",
      "commands": [
        "docker --version",
        "docker run hello-world"
      ],
      "narration_start": 3.0,
      "narration_end": 25.5
    },
    {
      "id": "shot_03",
      "type": "slide",
      "template": "code_highlight",
      "data": {
        "code": "FROM ubuntu:22.04\nRUN apt-get update",
        "language": "dockerfile",
        "highlights": [[0, 1]]
      },
      "duration": 15.0
    }
  ]
}
```

**Configuration:**

```yaml
# config/video_pipeline.yaml
video_pipeline:
  resolution: 1920x1080
  fps: 30
  codec: libx264
  preset: medium  # faster for dev, slow for production
  crf: 23  # Quality (lower = better, 18-28 recommended)
  
  audio:
    codec: aac
    bitrate: 192k
    target_lufs: -16
  
  captions:
    enabled: true
    font: "Arial"
    size: 24
    position: "bottom"
    style: "box"  # or outline
  
  background_music:
    enabled: true
    volume: -24  # dB, ducked behind narration
    fade_in: 2.0
    fade_out: 2.0
  
  caching:
    enabled: true
    cache_dir: /cache/video
    invalidate_on_script_change: true
```

---

### 6. Sandbox Manager

**Responsibility:** Ephemeral container provisioning, isolation, validation.

**Tech Stack:**
- **Container Runtime:** Docker Engine with gVisor for extra isolation
- **Orchestration:** Docker Compose for multi-container sandboxes
- **Terminal:** xterm.js (frontend) + ttyd (backend)
- **Code Editor:** Monaco Editor (VS Code in browser)
- **Networking:** Isolated bridge networks with no internet by default

**Sandbox Lifecycle:**

```python
# ddi_ai/sandbox/manager.py
class SandboxManager:
    async def create_sandbox(
        self,
        lesson_id: str,
        spec: SandboxSpec,
        student_id: str
    ) -> SandboxInstance:
        """
        1. Pull pre-built image (e.g., docker:dind, python:3.11, node:20)
        2. Apply resource limits (CPU, memory, disk)
        3. Mount starter files and validator script
        4. Create isolated network
        5. Start container with TTL timer
        6. Return connection URL and credentials
        """
        pass
    
    async def validate_completion(
        self,
        sandbox_id: str
    ) -> ValidationResult:
        """
        Execute validator script inside sandbox.
        Validator checks REAL state (files, processes, network).
        Returns pass/fail with detailed feedback.
        """
        pass
    
    async def teardown_sandbox(self, sandbox_id: str):
        """Stop container, remove volumes, release resources"""
        pass
```

**Sandbox Specification:**

```json
// sandboxes/s01e01-sandbox-spec.json
{
  "lesson_id": "s01e01",
  "title": "Run Your First Container",
  "image": "docker:24-dind",
  "resources": {
    "cpu": "1.0",
    "memory": "2Gi",
    "disk": "10Gi"
  },
  "ttl_minutes": 60,
  "network": "isolated",
  "starter_files": [
    {
      "path": "/workspace/README.md",
      "content": "# Task: Run the hello-world container..."
    }
  ],
  "tasks": [
    {
      "id": "task_01",
      "instruction": "Run `docker run hello-world`",
      "hint": "Make sure Docker daemon is running first",
      "validator": "validators/s01e01-task01.sh"
    }
  ],
  "reference_solution": "solutions/s01e01.sh"
}
```

**Validator Example:**

```bash
#!/bin/bash
# validators/s01e01-task01.sh

# Check that hello-world container was run
CONTAINER_COUNT=$(docker ps -a --filter ancestor=hello-world --format "{{.ID}}" | wc -l)

if [ "$CONTAINER_COUNT" -ge 1 ]; then
  echo '{"passed": true, "message": "✓ Successfully ran hello-world container"}'
  exit 0
else
  echo '{"passed": false, "message": "✗ hello-world container not found. Run: docker run hello-world"}'
  exit 1
fi
```

---

### 7. RAG Store

**Responsibility:** Vector storage for research, course content, and student queries.

**Tech Stack:**
- **Database:** PostgreSQL 16 with pgvector extension
- **Embeddings:** OpenAI text-embedding-3-small or sentence-transformers
- **Chunking:** LangChain RecursiveCharacterTextSplitter
- **Retrieval:** Semantic search with reranking

**Schema:**

```sql
-- migrations/001_rag_store.sql
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE documents (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    course_id TEXT NOT NULL,
    doc_type TEXT NOT NULL,  -- 'research', 'script', 'transcript', 'quiz'
    content TEXT NOT NULL,
    embedding vector(1536),  -- Adjust dimension based on model
    metadata JSONB,
    created_at TIMESTAMP DEFAULT NOW()
);

CREATE INDEX ON documents USING ivfflat (embedding vector_cosine_ops);
CREATE INDEX ON documents (course_id);
CREATE INDEX ON documents (doc_type);
```

**Query Interface:**

```python
# ddi_ai/rag/store.py
class RAGStore:
    async def add_documents(
        self,
        course_id: str,
        doc_type: str,
        texts: list[str],
        metadata: list[dict]
    ):
        """Chunk, embed, and store documents"""
        pass
    
    async def search(
        self,
        query: str,
        course_id: str | None = None,
        doc_type: str | None = None,
        top_k: int = 5
    ) -> list[Document]:
        """Semantic search with optional filtering"""
        pass
```

---

## Data Models

### Course Metadata

```python
# ddi_ai/models/course.py
from pydantic import BaseModel, Field
from datetime import datetime

class Course(BaseModel):
    id: str = Field(description="Kebab-case ID (e.g., docker-fundamentals)")
    program: str = Field(description="Original program name input")
    title: str = Field(description="Display title")
    level: str = Field(description="beginner, intermediate, advanced")
    language: str = Field(description="ISO language code")
    voice_profile_id: str
    
    total_hours: float
    seasons: list[Season]
    capstone: Capstone
    
    brand_kit: BrandKit
    created_at: datetime
    updated_at: datetime
    
    landing_page_url: str | None = None
    trailer_video_url: str | None = None

class Season(BaseModel):
    id: str  # s01, s02, ...
    title: str
    lessons: list[Lesson]
    quiz: Quiz
    project: Project

class Lesson(BaseModel):
    id: str  # s01e01, s01e02, ...
    title: str
    duration_minutes: int
    
    script_path: Path
    video_path: Path
    audio_path: Path
    thumbnail_path: Path
    
    transcript: str
    captions_path: Path
    
    learning_outcomes: list[str]
    prerequisites: list[str]
    
    sandbox_spec_path: Path | None = None
    interactive_widgets: list[dict] = []
```

### Voice Profile

```python
# ddi_ai/models/voice.py
class VoiceProfile(BaseModel):
    id: str
    user_id: str
    name: str
    language: str
    
    enrollment_method: Literal["microphone", "upload"]
    audio_duration_seconds: float
    clone_mode: Literal["instant", "high_fidelity"]
    
    provider: str  # elevenlabs, xtts, etc.
    provider_voice_id: str
    
    embedding: list[float]  # Speaker verification embedding
    quality_score: float  # 0-1
    
    consent_signature: str
    consent_date: datetime
    consent_scope: str
    consent_expiry: datetime | None = None
    
    status: Literal["active", "training", "failed", "revoked"]
    created_at: datetime
    updated_at: datetime
```

### Generation Run State

```python
# ddi_ai/models/run.py
class GenerationRun(BaseModel):
    id: str
    course_id: str
    status: Literal["running", "paused", "completed", "failed"]
    
    current_phase: Literal[
        "understand", "scope_check", "voice_check",
        "spec", "execute", "verify", "deliver"
    ]
    current_task: str | None = None
    
    checkpoint: dict  # Serialized state for resume
    logs: list[LogEntry]
    
    started_at: datetime
    completed_at: datetime | None = None
    error: str | None = None
```

---

## Testing Strategy

### Unit Tests

**Scope:** Individual functions and classes in isolation.

**Framework:** pytest with fixtures

**Examples:**

```python
# tests/unit/test_voice_quality.py
def test_speaker_similarity_calculation():
    checker = VoiceQualityChecker()
    embedding1 = np.random.rand(256)
    embedding2 = embedding1 + 0.01  # Very similar
    
    similarity = checker.compute_similarity(embedding1, embedding2)
    assert similarity > 0.95

def test_wer_calculation():
    checker = VoiceQualityChecker()
    reference = "This is a test"
    hypothesis = "This is a fest"
    
    wer = checker.compute_wer(reference, hypothesis)
    assert wer == 0.25  # 1 error out of 4 words
```

**Coverage Target:** 80% for core logic (voice engine, curriculum engine, orchestrator)

**Run Unit Tests:**

```bash
pytest tests/unit -v --cov=ddi_ai --cov-report=html
```

---

### Integration Tests

**Scope:** Multi-component workflows with real services.

**Framework:** pytest + Docker testcontainers

**Examples:**

```python
# tests/integration/test_voice_pipeline.py
@pytest.mark.integration
async def test_voice_enrollment_and_synthesis(postgres, redis, s3):
    """Test complete voice workflow: enroll → clone → synthesize → verify"""
    
    # 1. Enroll voice
    voice_engine = VoiceEngine(provider="elevenlabs")
    audio_path = Path("tests/fixtures/sample_voice.wav")
    
    profile = await voice_engine.enroll_voice(
        user_id="test_user",
        audio_files=[audio_path],
        consent_signature="test_signature"
    )
    assert profile.status == "active"
    
    # 2. Synthesize text
    output = await voice_engine.synthesize(
        text="Welcome to the Docker course",
        voice_id=profile.id,
        output_path=Path("/tmp/test_narration.wav")
    )
    assert output.audio_path.exists()
    
    # 3. Verify quality
    quality = await voice_engine.verify_quality(
        audio_path=output.audio_path,
        script_text="Welcome to the Docker course",
        reference_embedding=profile.embedding
    )
    assert quality.speaker_similarity >= 0.80
    assert quality.wer <= 0.03
```

**Run Integration Tests:**

```bash
# Start test services
docker compose -f docker-compose.test.yml up -d

# Run tests
pytest tests/integration -v --maxfail=1

# Cleanup
docker compose -f docker-compose.test.yml down -v
```

---

### End-to-End Tests

**Scope:** Complete course generation from program name to published output.

**Framework:** pytest + Playwright for UI tests

**Examples:**

```python
# tests/e2e/test_course_generation.py
@pytest.mark.e2e
@pytest.mark.slow
async def test_generate_mini_course():
    """Generate a minimal 1-lesson course and verify all outputs"""
    
    orchestrator = OrchestratorAgent()
    
    result = await orchestrator.generate_course(
        program="Git Basics - Introduction Only",
        level="beginner",
        voice_profile_id="demo-voice",
        mode="auto"  # No approval needed
    )
    
    assert result.status == "completed"
    
    # Verify outputs exist
    output_dir = Path(result.output_dir)
    assert (output_dir / "course.json").exists()
    assert (output_dir / "curriculum.json").exists()
    assert (output_dir / "scripts/s01e01.md").exists()
    assert (output_dir / "videos/s01e01.mp4").exists()
    assert (output_dir / "audio/s01e01-narration.wav").exists()
    assert (output_dir / "thumbnails/s01e01-thumb.png").exists()
    
    # Verify video is valid
    video_path = output_dir / "videos/s01e01.mp4"
    probe = ffmpeg.probe(str(video_path))
    assert probe["format"]["duration"] > 0
    assert any(s["codec_type"] == "video" for s in probe["streams"])
    assert any(s["codec_type"] == "audio" for s in probe["streams"])
```

**Run E2E Tests:**

```bash
# Full stack must be running
docker compose up -d

# Run E2E suite (takes 20-30 min)
pytest tests/e2e -v -s --timeout=3600

# Or run a single fast test
pytest tests/e2e/test_course_generation.py::test_generate_mini_course -v
```

---

### Property-Based Tests

**Note:** This system is NOT well-suited for property-based testing because:
- Course generation is non-deterministic (LLM outputs vary)
- External dependencies (APIs, sandboxes) have side effects
- Most components involve integration, not pure functions

**Where PBT CAN be used:**
- Curriculum DAG validation (no cycles, all prerequisites met)
- Audio processing functions (denoise, normalize are deterministic)
- Validator script parsing and execution

**Example:**

```python
# tests/property/test_curriculum_validation.py
from hypothesis import given, strategies as st

@given(st.lists(st.text(min_size=1), min_size=1, max_size=20))
def test_curriculum_has_no_cycles(lesson_ids):
    """For any list of lessons, prerequisite graph should be acyclic"""
    
    engine = CurriculumEngine()
    curriculum = engine.generate_curriculum_structure(lesson_ids)
    
    # Build graph
    graph = nx.DiGraph()
    for lesson in curriculum.all_lessons:
        graph.add_node(lesson.id)
        for prereq in lesson.prerequisites:
            graph.add_edge(prereq, lesson.id)
    
    # Check for cycles
    assert nx.is_directed_acyclic_graph(graph)
```

---

## Error Handling

### Retry Strategy

All external API calls use exponential backoff:

```python
# ddi_ai/utils/retry.py
from tenacity import retry, stop_after_attempt, wait_exponential

@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=30),
    reraise=True
)
async def call_llm(prompt: str) -> str:
    """LLM calls with automatic retry"""
    pass

@retry(
    stop=stop_after_attempt(5),
    wait=wait_exponential(multiplier=1, min=1, max=60)
)
async def synthesize_voice(text: str, voice_id: str) -> Path:
    """Voice synthesis with aggressive retry"""
    pass
```

### Fallback Chains

**Voice Synthesis Fallback:**

```python
# ddi_ai/voice_engine/fallback.py
class VoiceEngineFallback:
    async def synthesize_with_fallback(
        self,
        text: str,
        voice_profile_id: str
    ) -> tuple[Path, str]:
        """
        Fallback chain:
        1. Try cloned voice (primary provider)
        2. Try cloned voice (alternate provider)
        3. Try licensed stock voice
        4. Raise error and alert user
        
        Returns (audio_path, provider_used)
        """
        try:
            return await self.primary_provider.synthesize(text, voice_profile_id)
        except Exception as e:
            logger.warning(f"Primary provider failed: {e}")
            
            try:
                return await self.alternate_provider.synthesize(text, voice_profile_id)
            except Exception as e:
                logger.error(f"Alternate provider failed: {e}")
                
                # Last resort: stock voice
                stock_audio = await self.stock_provider.synthesize(text, "default")
                await self.send_alert(
                    f"Course {self.course_id} using stock voice due to synthesis failure"
                )
                return stock_audio, "stock"
```

### Graceful Degradation

**Video Rendering:**
- If screen capture fails → render slides only + warning
- If generative video API fails → fall back to slides
- If thumbnail generation fails → use generic template

**Sandbox Provisioning:**
- If Docker unavailable → provide read-only demo environment
- If resource limits exceeded → queue sandbox creation

### Error Reporting

All errors are logged to structured JSON:

```json
{
  "timestamp": "2024-01-15T10:30:00Z",
  "level": "error",
  "course_id": "docker-fundamentals",
  "phase": "execute",
  "task": "render_video_s01e03",
  "error_type": "ScreenCaptureError",
  "message": "Failed to connect to sandbox terminal",
  "stack_trace": "...",
  "retry_count": 2,
  "will_retry": true
}
```

---

## Deployment

### Local Development Setup

**Prerequisites:**
- Docker Desktop 4.20+ with Compose V2
- Node.js 20+ and npm
- Python 3.11+ with pip
- Git

**Step-by-Step:**

```bash
# 1. Clone repository
git clone https://github.com/desert-diamond-inc/ddi-ai.git
cd ddi-ai

# 2. Copy environment template
cp .env.example .env

# Edit .env with your API keys:
# - OPENAI_API_KEY (required)
# - ELEVENLABS_API_KEY (required)
# - REPLICATE_API_KEY (optional, for image gen)
# - BROWSERLESS_KEY (optional, for web scraping)

# 3. Start all services
docker compose up -d

# 4. Watch logs
docker compose logs -f orchestrator

# 5. Initialize database
docker compose exec orchestrator python -m ddi_ai.db.migrate

# 6. Seed demo voice
docker compose exec orchestrator python -m ddi_ai.cli seed-voice \
  --name "Demo Voice" \
  --audio tests/fixtures/demo_voice.wav

# 7. Open web UI
open http://localhost:3000

# 8. Generate test course
docker compose exec orchestrator python -m ddi_ai.cli generate \
  --program "Git Basics" \
  --mode review \
  --voice-profile demo-voice
```

**Docker Compose Configuration:**

```yaml
# docker-compose.yml
version: '3.9'

services:
  # Orchestrator (main agent)
  orchestrator:
    build:
      context: .
      dockerfile: docker/Dockerfile.orchestrator
    ports:
      - "8080:8080"
    environment:
      - DATABASE_URL=postgresql://ddi:ddi@postgres:5432/ddi_ai
      - REDIS_URL=redis://redis:6379/0
      - S3_ENDPOINT=http://minio:9000
      - OPENAI_API_KEY=${OPENAI_API_KEY}
      - ELEVENLABS_API_KEY=${ELEVENLABS_API_KEY}
    volumes:
      - ./output:/app/output
      - ./config:/app/config
    depends_on:
      - postgres
      - redis
      - minio
    restart: unless-stopped
  
  # Voice Engine
  voice-engine:
    build:
      context: .
      dockerfile: docker/Dockerfile.voice
    ports:
      - "8081:8081"
    environment:
      - DATABASE_URL=postgresql://ddi:ddi@postgres:5432/ddi_ai
      - S3_ENDPOINT=http://minio:9000
      - ELEVENLABS_API_KEY=${ELEVENLABS_API_KEY}
    volumes:
      - ./cache/voice:/app/cache
    depends_on:
      - postgres
      - minio
    restart: unless-stopped
  
  # Video Pipeline
  video-pipeline:
    build:
      context: .
      dockerfile: docker/Dockerfile.video
    ports:
      - "8082:8082"
    environment:
      - S3_ENDPOINT=http://minio:9000
      - SANDBOX_MANAGER_URL=http://sandbox-manager:8083
    volumes:
      - ./cache/video:/app/cache
      - /var/run/docker.sock:/var/run/docker.sock  # For sandbox access
    depends_on:
      - minio
      - sandbox-manager
    restart: unless-stopped
  
  # Sandbox Manager
  sandbox-manager:
    build:
      context: .
      dockerfile: docker/Dockerfile.sandbox
    ports:
      - "8083:8083"
    privileged: true  # Required for Docker-in-Docker
    environment:
      - DOCKER_HOST=unix:///var/run/docker.sock
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
      - ./sandbox-images:/app/images
    restart: unless-stopped
  
  # Web UI
  web-ui:
    build:
      context: ./web-ui
      dockerfile: Dockerfile
    ports:
      - "3000:3000"
    environment:
      - NEXT_PUBLIC_API_URL=http://localhost:8080
    depends_on:
      - orchestrator
    restart: unless-stopped
  
  # PostgreSQL with pgvector
  postgres:
    image: pgvector/pgvector:pg16
    ports:
      - "5432:5432"
    environment:
      - POSTGRES_USER=ddi
      - POSTGRES_PASSWORD=ddi
      - POSTGRES_DB=ddi_ai
    volumes:
      - postgres-data:/var/lib/postgresql/data
    restart: unless-stopped
  
  # Redis (state store + task queue)
  redis:
    image: redis:7-alpine
    ports:
      - "6379:6379"
    volumes:
      - redis-data:/data
    restart: unless-stopped
  
  # MinIO (S3-compatible storage)
  minio:
    image: minio/minio:latest
    ports:
      - "9000:9000"
      - "9001:9001"
    environment:
      - MINIO_ROOT_USER=ddi
      - MINIO_ROOT_PASSWORD=ddi-secret
    command: server /data --console-address ":9001"
    volumes:
      - minio-data:/data
    restart: unless-stopped
  
  # Celery Workers (parallel task execution)
  celery-worker:
    build:
      context: .
      dockerfile: docker/Dockerfile.orchestrator
    command: celery -A ddi_ai.tasks worker --loglevel=info --concurrency=4
    environment:
      - DATABASE_URL=postgresql://ddi:ddi@postgres:5432/ddi_ai
      - REDIS_URL=redis://redis:6379/0
      - S3_ENDPOINT=http://minio:9000
      - OPENAI_API_KEY=${OPENAI_API_KEY}
    depends_on:
      - postgres
      - redis
      - minio
    restart: unless-stopped
    deploy:
      replicas: 2

volumes:
  postgres-data:
  redis-data:
  minio-data:
```

---

### Production Deployment (Kubernetes)

**Target Environment:**
- **Cloud:** AWS EKS, GCP GKE, or Azure AKS
- **Nodes:** 3+ nodes with GPU support (for self-hosted TTS)
- **Ingress:** NGINX Ingress Controller with TLS
- **Storage:** S3 (AWS) or GCS (GCP) for assets
- **Database:** Managed PostgreSQL (RDS, Cloud SQL, Azure Database)
- **Secrets:** Vault, AWS Secrets Manager, or GCP Secret Manager

**Kubernetes Manifests:**

```yaml
# k8s/namespace.yaml
apiVersion: v1
kind: Namespace
metadata:
  name: ddi-ai
---
# k8s/orchestrator-deployment.yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: orchestrator
  namespace: ddi-ai
spec:
  replicas: 2
  selector:
    matchLabels:
      app: orchestrator
  template:
    metadata:
      labels:
        app: orchestrator
    spec:
      containers:
      - name: orchestrator
        image: ddi-ai/orchestrator:latest
        ports:
        - containerPort: 8080
        env:
        - name: DATABASE_URL
          valueFrom:
            secretKeyRef:
              name: ddi-secrets
              key: database-url
        - name: REDIS_URL
          value: redis://redis:6379/0
        - name: S3_ENDPOINT
          value: https://s3.amazonaws.com
        - name: OPENAI_API_KEY
          valueFrom:
            secretKeyRef:
              name: ddi-secrets
              key: openai-api-key
        resources:
          requests:
            memory: "2Gi"
            cpu: "1000m"
          limits:
            memory: "4Gi"
            cpu: "2000m"
        livenessProbe:
          httpGet:
            path: /health
            port: 8080
          initialDelaySeconds: 30
          periodSeconds: 10
        readinessProbe:
          httpGet:
            path: /ready
            port: 8080
          initialDelaySeconds: 10
          periodSeconds: 5
---
# k8s/orchestrator-service.yaml
apiVersion: v1
kind: Service
metadata:
  name: orchestrator
  namespace: ddi-ai
spec:
  selector:
    app: orchestrator
  ports:
  - port: 8080
    targetPort: 8080
  type: ClusterIP
---
# k8s/voice-engine-deployment.yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: voice-engine
  namespace: ddi-ai
spec:
  replicas: 2
  selector:
    matchLabels:
      app: voice-engine
  template:
    metadata:
      labels:
        app: voice-engine
    spec:
      nodeSelector:
        cloud.google.com/gke-accelerator: nvidia-tesla-t4  # GPU node
      containers:
      - name: voice-engine
        image: ddi-ai/voice-engine:latest
        ports:
        - containerPort: 8081
        env:
        - name: ELEVENLABS_API_KEY
          valueFrom:
            secretKeyRef:
              name: ddi-secrets
              key: elevenlabs-api-key
        resources:
          requests:
            memory: "8Gi"
            cpu: "2000m"
            nvidia.com/gpu: 1
          limits:
            memory: "16Gi"
            cpu: "4000m"
            nvidia.com/gpu: 1
---
# k8s/ingress.yaml
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: ddi-ai-ingress
  namespace: ddi-ai
  annotations:
    cert-manager.io/cluster-issuer: letsencrypt-prod
    nginx.ingress.kubernetes.io/proxy-body-size: "100m"
spec:
  ingressClassName: nginx
  tls:
  - hosts:
    - ddi-ai.desertdiamondinc.com
    secretName: ddi-ai-tls
  rules:
  - host: ddi-ai.desertdiamondinc.com
    http:
      paths:
      - path: /api
        pathType: Prefix
        backend:
          service:
            name: orchestrator
            port:
              number: 8080
      - path: /
        pathType: Prefix
        backend:
          service:
            name: web-ui
            port:
              number: 3000
```

**Deployment Steps:**

```bash
# 1. Setup kubectl context
gcloud container clusters get-credentials ddi-ai-cluster --region us-central1

# 2. Create namespace
kubectl apply -f k8s/namespace.yaml

# 3. Create secrets
kubectl create secret generic ddi-secrets \
  --namespace ddi-ai \
  --from-literal=database-url="postgresql://..." \
  --from-literal=openai-api-key="${OPENAI_API_KEY}" \
  --from-literal=elevenlabs-api-key="${ELEVENLABS_API_KEY}"

# 4. Deploy database (or use managed service)
kubectl apply -f k8s/postgres.yaml

# 5. Deploy Redis
kubectl apply -f k8s/redis.yaml

# 6. Deploy core services
kubectl apply -f k8s/orchestrator-deployment.yaml
kubectl apply -f k8s/voice-engine-deployment.yaml
kubectl apply -f k8s/video-pipeline-deployment.yaml
kubectl apply -f k8s/sandbox-manager-deployment.yaml
kubectl apply -f k8s/web-ui-deployment.yaml

# 7. Deploy services
kubectl apply -f k8s/orchestrator-service.yaml
kubectl apply -f k8s/voice-engine-service.yaml
# ... (other services)

# 8. Deploy ingress
kubectl apply -f k8s/ingress.yaml

# 9. Verify deployment
kubectl get pods -n ddi-ai
kubectl get svc -n ddi-ai
kubectl get ingress -n ddi-ai

# 10. Check logs
kubectl logs -n ddi-ai -l app=orchestrator -f
```

**Scaling Configuration:**

```yaml
# k8s/hpa.yaml (Horizontal Pod Autoscaler)
apiVersion: autoscaling/v2
kind: HorizontalPodAutoscaler
metadata:
  name: orchestrator-hpa
  namespace: ddi-ai
spec:
  scaleTargetRef:
    apiVersion: apps/v1
    kind: Deployment
    name: orchestrator
  minReplicas: 2
  maxReplicas: 10
  metrics:
  - type: Resource
    resource:
      name: cpu
      target:
        type: Utilization
        averageUtilization: 70
  - type: Resource
    resource:
      name: memory
      target:
        type: Utilization
        averageUtilization: 80
```

---

## Development Phases (Incremental Build)

### Phase 1: Core Infrastructure (Weeks 1-2)

**Goal:** Minimal orchestrator that can research a topic and generate a curriculum.

**Deliverables:**
- Orchestrator agent with UNDERSTAND and SPEC phases
- Basic LLM integration (OpenAI or Anthropic)
- Web search tool integration
- Curriculum engine with prerequisite ordering
- CLI for testing
- PostgreSQL + Redis setup
- Docker Compose development environment

**Testing:**
```bash
python -m ddi_ai.cli generate --program "Git Basics" --mode plan
# Should output: requirements.md, curriculum.json
```

---

### Phase 2: Voice Engine (Weeks 3-4)

**Goal:** Voice enrollment, cloning, synthesis, and quality verification.

**Deliverables:**
- Voice Studio web UI (React)
- Microphone enrollment with live meter
- Upload enrollment with audio processing pipeline
- ElevenLabs provider integration
- Speaker similarity and WER verification
- Voice profile management API
- Consent recording and verification

**Testing:**
```bash
# Enroll voice via CLI
python -m ddi_ai.cli enroll-voice \
  --user test_user \
  --name "Test Voice" \
  --audio sample.wav

# Synthesize text
python -m ddi_ai.cli synthesize \
  --voice-id test-voice \
  --text "Welcome to the Docker course" \
  --output test_narration.wav

# Verify quality
python -m ddi_ai.cli verify-voice \
  --audio test_narration.wav \
  --script "Welcome to the Docker course" \
  --voice-id test-voice
```

---

### Phase 3: Content Generation (Weeks 5-6)

**Goal:** Generate scripts, narration, and thumbnails.

**Deliverables:**
- Scriptwriter sub-agent
- Narration synthesis pipeline
- Thumbnail generation with brand kit
- RAG store for research and course content
- EXECUTE phase implementation
- Task parallelization with Celery

**Testing:**
```bash
# Generate complete scripts and audio
python -m ddi_ai.cli generate \
  --program "Docker Basics" \
  --mode auto \
  --voice-profile test-voice \
  --stop-after scripts

# Check outputs
ls output/docker-basics/scripts/
ls output/docker-basics/audio/
ls output/docker-basics/thumbnails/
```

---

### Phase 4: Video Pipeline (Weeks 7-9)

**Goal:** Render MP4 videos with screen captures and slides.

**Deliverables:**
- Video pipeline with Remotion + FFmpeg
- Screen capture with Playwright
- Terminal capture with asciinema
- Shot list parser
- Caption generation and burn-in
- Background music with ducking
- Video quality checks

**Testing:**
```bash
# Render single lesson
python -m ddi_ai.cli render-video \
  --lesson-id s01e01 \
  --script scripts/s01e01.md \
  --audio audio/s01e01-narration.wav \
  --output videos/s01e01.mp4

# Verify video
ffmpeg -i videos/s01e01.mp4 -f null -
ffprobe videos/s01e01.mp4
```

---

### Phase 5: Sandbox Environment (Weeks 10-11)

**Goal:** Ephemeral containers for hands-on practice.

**Deliverables:**
- Sandbox manager with Docker integration
- Pre-built images (docker:dind, python:3.11, node:20)
- Terminal UI with xterm.js + ttyd
- Validator script execution
- Resource limits and TTL
- Isolation and security

**Testing:**
```bash
# Create sandbox
SANDBOX_ID=$(python -m ddi_ai.cli create-sandbox \
  --lesson-id s01e01 \
  --student-id test_student)

# Connect to sandbox
curl http://localhost:7681  # ttyd terminal

# Run validator
python -m ddi_ai.cli validate-sandbox --sandbox-id $SANDBOX_ID
# Expected: {"passed": true, "message": "✓ All tasks completed"}

# Teardown
python -m ddi_ai.cli teardown-sandbox --sandbox-id $SANDBOX_ID
```

---

### Phase 6: Quality Gates and Verification (Week 12)

**Goal:** Automated quality checks before publication.

**Deliverables:**
- QA Critic sub-agent
- Coverage verification (outcomes → lessons/quizzes/tasks)
- Accuracy verification (commands execute correctly)
- Voice fidelity verification (similarity, WER, artifacts)
- Accessibility checks (WCAG 2.1 AA compliance)
- VERIFY phase implementation

**Testing:**
```bash
# Run quality gates
python -m ddi_ai.cli verify-course \
  --course-id docker-basics \
  --output reports/quality-gates.json

# Expected output:
# {
#   "coverage": {"passed": true, "gaps": []},
#   "accuracy": {"passed": true, "failed_commands": []},
#   "voice_fidelity": {"passed": true, "low_quality_lessons": []},
#   "accessibility": {"passed": true, "violations": []}
# }
```

---

### Phase 7: Interactive Features (Weeks 13-14)

**Goal:** AI Tutor, interactive widgets, quizzes.

**Deliverables:**
- RAG-based AI Tutor with streaming synthesis
- Checkpoint questions in videos
- Interactive widgets (drag-drop, flashcards, command-builder)
- Quiz generation and grading
- Progress tracking and adaptive learning
- Interactive Designer sub-agent

**Testing:**
```bash
# Test AI Tutor
curl -X POST http://localhost:8080/api/tutor/ask \
  -H "Content-Type: application/json" \
  -d '{
    "course_id": "docker-basics",
    "student_id": "test_student",
    "question": "What is the difference between CMD and ENTRYPOINT?"
  }'
```

---

### Phase 8: End-to-End Integration and Polish (Weeks 15-16)

**Goal:** Complete workflow from input to published course.

**Deliverables:**
- DELIVER phase implementation
- Publisher sub-agent
- Landing page generation
- Trailer video creation
- Course hosting and CDN integration
- Crash recovery and resume functionality
- Monitoring and alerting
- Documentation and deployment guides

**Testing:**
```bash
# Full E2E test
python -m ddi_ai.cli generate \
  --program "Docker Fundamentals" \
  --mode auto \
  --voice-profile production-voice \
  --level beginner \
  --language en

# Verify published course
curl http://localhost:3000/courses/docker-fundamentals
# Should return course landing page

# Check all artifacts
ls -R output/docker-fundamentals/
# Should contain: scripts/, videos/, audio/, thumbnails/, sandboxes/, quizzes/, reports/
```

---

## Configuration Examples

### Environment Variables

```bash
# .env
# ====================
# REQUIRED
# ====================
OPENAI_API_KEY=sk-...
ANTHROPIC_API_KEY=sk-ant-...
ELEVENLABS_API_KEY=sk_...

# ====================
# DATABASE
# ====================
DATABASE_URL=postgresql://ddi:ddi@postgres:5432/ddi_ai
REDIS_URL=redis://redis:6379/0

# ====================
# STORAGE
# ====================
S3_ENDPOINT=http://minio:9000
S3_ACCESS_KEY=ddi
S3_SECRET_KEY=ddi-secret
S3_BUCKET=ddi-courses

# ====================
# OPTIONAL
# ====================
CARTESIA_API_KEY=...
REPLICATE_API_KEY=...
BROWSERLESS_KEY=...
DEEPGRAM_API_KEY=...

# ====================
# VOICE PROVIDERS
# ====================
VOICE_PROVIDER=elevenlabs  # or xtts, f5tts, cartesia
XTTS_MODEL_PATH=/models/xtts-v2

# ====================
# FEATURE FLAGS
# ====================
ENABLE_GENERATIVE_VIDEO=false
ENABLE_AI_TUTOR=true
ENABLE_SANDBOXES=true

# ====================
# MONITORING
# ====================
SENTRY_DSN=...
SLACK_WEBHOOK_URL=...
```

---

### Orchestrator Configuration

```yaml
# config/orchestrator.yaml
orchestrator:
  llm:
    provider: openai
    model: gpt-4-turbo-2024-04-09
    temperature: 0.7
    max_tokens: 4096
    timeout: 120
  
  phases:
    understand:
      max_search_queries: 10
      required_sources: 3
      research_depth: comprehensive  # or quick, deep
    
    scope_check:
      max_clarifying_questions: 1
      auto_split_threshold: 0.7  # Split if topic coherence < 0.7
    
    voice_check:
      require_consent: true
      min_audio_duration: 180  # 3 minutes
    
    spec:
      auto_approve: false
      generate_requirements: true
      generate_design: true
      generate_tasks: true
    
    execute:
      parallel_tasks: 4
      timeout_per_task: 3600
      retry_failed_tasks: true
      max_retries: 3
    
    verify:
      required_gates:
        - coverage
        - accuracy
        - voice_fidelity
        - accessibility
      block_on_failure: true
    
    deliver:
      generate_landing_page: true
      generate_trailer: true
      publish_to_cdn: true
  
  resume:
    enabled: true
    checkpoint_frequency: 300  # seconds
    save_location: /data/checkpoints
  
  sub_agents:
    researcher:
      max_concurrent: 2
      timeout: 600
    scriptwriter:
      max_concurrent: 4
      timeout: 900
    video_producer:
      max_concurrent: 2
      timeout: 1800
```

---

## Monitoring and Observability

### Metrics to Track

1. **Course Generation:**
   - Time to complete (by phase)
   - Success rate
   - Retry count per task
   - Quality gate pass rate

2. **Voice Engine:**
   - Synthesis time per minute of audio
   - Quality verification pass rate
   - Speaker similarity distribution
   - WER distribution

3. **Video Pipeline:**
   - Render time per minute of video
   - Screen capture success rate
   - Cache hit rate

4. **Sandboxes:**
   - Active sandbox count
   - Resource utilization (CPU, memory)
   - Validation pass rate

### Logging

```python
# ddi_ai/utils/logging_config.py
import structlog

structlog.configure(
    processors=[
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.add_log_level,
        structlog.processors.JSONRenderer()
    ],
    logger_factory=structlog.PrintLoggerFactory(),
)

logger = structlog.get_logger()

# Usage
logger.info(
    "course_generation_started",
    course_id="docker-basics",
    program="Docker",
    voice_profile_id="test-voice"
)
```

### Alerts

```yaml
# config/alerts.yaml
alerts:
  course_generation_failed:
    condition: status == "failed"
    channels: [slack, email]
    message: "Course generation failed: {course_id}"
  
  voice_quality_low:
    condition: speaker_similarity < 0.75
    channels: [slack]
    message: "Low voice quality in {lesson_id}: similarity={speaker_similarity}"
  
  sandbox_resource_exhausted:
    condition: active_sandboxes > 100
    channels: [slack, pagerduty]
    message: "Sandbox resource limit reached"
```

---

## Next Steps

### Immediate Actions

1. **Setup Development Environment:**
   ```bash
   git clone https://github.com/desert-diamond-inc/ddi-ai.git
   cd ddi-ai
   cp .env.example .env
   # Edit .env with your API keys
   docker compose up -d
   ```

2. **Enroll a Voice:**
   - Open http://localhost:3000/voice-studio
   - Record 5 minutes of audio
   - Accept consent form
   - Wait for processing (~2 min)

3. **Generate First Course:**
   ```bash
   docker compose exec orchestrator python -m ddi_ai.cli generate \
     --program "Git Basics" \
     --mode review \
     --voice-profile your-voice-id
   ```

4. **Review Output:**
   ```bash
   ls -R output/git-basics/
   open output/git-basics/videos/s01e01.mp4
   ```

### Development Roadmap

**Week 1-2:** Core infrastructure + orchestrator
**Week 3-4:** Voice engine + enrollment UI
**Week 5-6:** Content generation (scripts, audio, thumbnails)
**Week 7-9:** Video pipeline + screen capture
**Week 10-11:** Sandbox environment
**Week 12:** Quality gates + verification
**Week 13-14:** Interactive features + AI Tutor
**Week 15-16:** End-to-end integration + polish

### Open Questions for User

1. **Voice Provider:** ElevenLabs (hosted, fast) or XTTS (self-hosted, private)?
2. **Video Style:** Screen-heavy technical or slide-heavy conceptual?
3. **Deployment:** Cloud (AWS/GCP/Azure) or on-premises?
4. **Budget:** How many courses per month? (Affects API costs)
5. **Domain Priority:** Start with technical (Docker, Python) or other (finance, trades)?

---

## Appendix: Tech Stack Summary

| Component | Technology | Version | Purpose |
|-----------|-----------|---------|---------|
| **Orchestrator** | Python + LangGraph | 3.11 / 0.0.30 | Main agent workflow |
| **LLM Client** | LiteLLM | 1.28.0 | Unified API for OpenAI/Anthropic/Azure |
| **Voice UI** | React + TypeScript | 18 / 5.3 | Voice enrollment interface |
| **Voice Engine** | Python + librosa | 3.11 / 0.10.1 | Audio processing pipeline |
| **TTS Providers** | ElevenLabs, XTTS-v2 | API / v2.0 | Voice synthesis |
| **ASR** | faster-whisper | 0.10.0 | Transcription for verification |
| **Video Render** | Remotion + FFmpeg | 4.0 / 6.1 | MP4 generation |
| **Screen Capture** | Playwright | 1.40.0 | Browser automation |
| **Terminal Capture** | asciinema + ttyd | 2.3 / 1.7 | Terminal recording |
| **Sandboxes** | Docker + gVisor | 24.0 / latest | Isolated practice environments |
| **Database** | PostgreSQL + pgvector | 16 / 0.5.1 | Structured + vector data |
| **Cache/Queue** | Redis | 7.2 | State store + Celery backend |
| **Storage** | MinIO (S3-compatible) | latest | Asset storage |
| **Task Queue** | Celery | 5.3.4 | Parallel task execution |
| **API Framework** | FastAPI | 0.108.0 | REST APIs |
| **Container Orchestration** | Kubernetes | 1.28+ | Production deployment |
| **Monitoring** | Prometheus + Grafana | latest | Metrics and dashboards |
| **Logging** | structlog | 23.2.0 | Structured JSON logs |

---

## Summary

DDI-Ai is a production-ready autonomous agent system that transforms a program name into a complete course with real videos, cloned voices, and hands-on sandboxes. The architecture is modular, scalable, and testable, with clear deployment paths for both local development and production Kubernetes clusters.

**Key Strengths:**
- Zero-prompt automation (program name → published course)
- Real voice cloning with quality verification
- Real screen captures (not mocked)
- Pluggable voice providers (hosted or self-hosted)
- Comprehensive quality gates
- Crash recovery and incremental regeneration

**Next Steps:**
1. Follow the Quick Start Guide to deploy locally
2. Enroll a voice in Voice Studio
3. Generate your first course
4. Review output and iterate on configuration
5. Deploy to production when ready

All code examples, configurations, and deployment manifests are production-ready templates that can be adapted to your specific infrastructure and requirements.
