# Implementation Plan: DDI-Ai Autonomous Course Creator

## Overview

This implementation plan breaks down the DDI-Ai system into incremental, testable milestones. Each phase builds on the previous one, allowing you to verify functionality before moving forward. The plan prioritizes getting a minimal end-to-end flow working first, then progressively adding sophistication.

**Build Philosophy:**
- Start with infrastructure and core agent loop
- Build vertically (complete flows) before horizontally (all features)
- Test each component before integration
- Enable manual testing at each checkpoint
- Defer advanced features (voice cloning, video rendering) until foundations are solid

---

## Tasks

- [x] 1. Project Foundation and Infrastructure Setup
  - [x] 1.1 Initialize project structure and dependencies
    - Create Python package structure: `ddi_ai/` with subdirectories for `orchestrator/`, `voice_engine/`, `video_pipeline/`, `curriculum/`, `rag/`, `sandbox/`, `models/`, `utils/`
    - Create `docker-compose.yml` for PostgreSQL (with pgvector), Redis, MinIO (S3 alternative)
    - Create `.env.example` with all required environment variables (API keys, database URLs, etc.)
    - Create `requirements.txt` with core dependencies: `fastapi`, `pydantic`, `sqlalchemy`, `celery`, `redis`, `psycopg2-binary`, `pgvector`, `langchain`, `langgraph`, `litellm`, `openai`, `anthropic`
    - Create `pyproject.toml` for package metadata
    - Create basic `README.md` with setup instructions
    - _Requirements: 4.1, 4.2, 4.3_
    - **Verification:** `docker compose up -d && docker compose ps` shows all services healthy
  
  - [x] 1.2 Set up database schema and migrations
    - Create Alembic migration setup
    - Create initial migration with `courses`, `voice_profiles`, `generation_runs`, `documents` (RAG) tables
    - Add pgvector extension and vector indexes
    - Create database connection manager with connection pooling
    - _Requirements: 4.7, 8.1, 8.4_
    - **Verification:** `alembic upgrade head` completes without errors, `psql` shows tables created

  - [x] 1.3 Implement configuration management system
    - Create `config/` directory with YAML files for each component
    - Create `ddi_ai/config/loader.py` that loads YAML + overrides with environment variables
    - Support config profiles (dev, test, prod)
    - Create config validation using Pydantic schemas
    - _Requirements: 4.8_
    - **Verification:** `python -m ddi_ai.config.loader --validate` passes for all profiles

- [x] 2. Checkpoint - Infrastructure Validation
  - Verify all Docker services running (PostgreSQL, Redis, MinIO)
  - Verify database migrations applied successfully
  - Verify configuration loading works for all profiles
  - Verify API keys present in `.env` (can be dummy keys for now)
  - Ensure all tests pass, ask the user if questions arise

- [x] 3. Core Data Models and Storage Layer
  - [x] 3.1 Implement Pydantic data models
    - Create `ddi_ai/models/course.py` with `Course`, `Season`, `Lesson`, `Quiz`, `Project`, `Capstone` models
    - Create `ddi_ai/models/voice.py` with `VoiceProfile`, `ConsentRecord` models
    - Create `ddi_ai/models/run.py` with `GenerationRun`, `LogEntry`, `Checkpoint` models
    - Add JSON serialization/deserialization methods
    - Add validation rules (e.g., lesson duration 5-15 minutes)
    - _Requirements: 1.2, 6.1, 8.1, 8.2_
    - **Verification:** `pytest tests/unit/test_models.py -v` passes all validation tests

  - [x] 3.2 Implement database repositories
    - Create `ddi_ai/storage/course_repository.py` with CRUD operations for courses
    - Create `ddi_ai/storage/voice_repository.py` with CRUD operations for voice profiles
    - Create `ddi_ai/storage/run_repository.py` with state persistence for generation runs
    - Add query methods (e.g., find active voice profiles, find courses by user)
    - Use SQLAlchemy async for all database operations
    - _Requirements: 8.4, 8.5, 2.9_
    - **Verification:** `pytest tests/integration/test_repositories.py -v` passes with test database

- [x] 4. Basic Orchestrator Agent (Minimal Loop)
  - [x] 4.1 Implement orchestrator agent skeleton
    - Create `ddi_ai/orchestrator/agent.py` with `OrchestratorAgent` class
    - Implement `generate_course()` method that executes UNDERSTAND → SPEC → EXECUTE → DELIVER phases (simplified)
    - Skip SCOPE CHECK, VOICE CHECK, VERIFY phases for now (add in later iterations)
    - Use in-memory state (no persistence yet)
    - Log each phase transition to console
    - _Requirements: 2.1, 2.2, 2.6_
    - **Verification:** `python -m ddi_ai.orchestrator.agent --program "Hello World"` completes without errors

  - [x] 4.2 Implement state persistence and resume capability
    - Create `ddi_ai/orchestrator/state_manager.py` for checkpoint save/load
    - Save checkpoint after each phase completion to Redis
    - Implement `resume_from` parameter to restart from any phase
    - Add crash recovery test (kill process mid-execution, resume)
    - _Requirements: 1.4, 2.9_
    - **Verification:** Kill process during phase 2, restart with `--resume-from`, verify continues correctly

  - [x] 4.3 Integrate LiteLLM for multi-provider LLM calls
    - Create `ddi_ai/llm/client.py` wrapper around LiteLLM
    - Support OpenAI, Anthropic, Azure providers via config
    - Add retry logic with exponential backoff
    - Add structured output support using JSON schema
    - Add token usage tracking and cost estimation
    - _Requirements: 4.8_
    - **Verification:** Test with mock LLM, then verify real call to OpenAI/Anthropic completes

- [x] 5. Checkpoint - Basic Agent Loop Working
  - Run end-to-end with simple program name (e.g., "Git Basics")
  - Verify orchestrator transitions through all phases
  - Verify state checkpoints saved correctly in Redis
  - Verify resume functionality works after interruption
  - Ensure all tests pass, ask the user if questions arise

- [x] 6. Research and Topic Understanding (UNDERSTAND Phase)
  - [x] 6.1 Implement web search and content fetching
    - Create `ddi_ai/research/search.py` with DuckDuckGo search integration
    - Add optional Browserless.io integration for JavaScript-heavy sites
    - Implement page content extraction and cleaning
    - Add citation extraction (title, URL, publish date)
    - Cache search results in RAG store to avoid redundant searches
    - _Requirements: 4.1, 2.1_
    - **Verification:** `python -m ddi_ai.research.search "Docker tutorial"` returns 5+ relevant results with citations

  - [x] 6.2 Implement Researcher sub-agent
    - Create `ddi_ai/agents/researcher.py` that spawns isolated LLM context
    - Implement topic investigation workflow: search → extract key concepts → build concept map
    - Generate structured topic map with prerequisites, categories, difficulty levels
    - Store research artifacts in RAG store for later retrieval
    - _Requirements: 2.1, 5.1_
    - **Verification:** Generate topic map for "Python", verify it contains fundamentals, OOP, async, etc.

  - [x] 6.3 Integrate Researcher into UNDERSTAND phase
    - Update orchestrator to delegate research to Researcher sub-agent
    - Pass program name and optional constraints (level, language) to Researcher
    - Store returned topic map in generation run state
    - Add logging for research sources and key findings
    - _Requirements: 2.1_
    - **Verification:** Run full orchestrator with "Docker", verify research phase completes with topic map

- [ ] 7. Curriculum Planning and Design (SPEC Phase)
  - [x] 7.1 Implement backward curriculum design algorithm
    - Create `ddi_ai/curriculum/engine.py` with `CurriculumEngine` class
    - Implement `generate_curriculum()` that creates 8-12 seasons with 4-8 lessons each
    - Use NetworkX to build prerequisite DAG and topological sort
    - Allocate lesson durations (5-15 min per lesson, total 8-12 hours)
    - Generate learning outcomes for each lesson
    - _Requirements: 3.1, 3.2, 3.3, 3.5_
    - **Verification:** Generate curriculum for "JavaScript", verify prerequisite ordering is correct

  - [x] 7.2 Implement Curriculum Architect sub-agent
    - Create `ddi_ai/agents/curriculum_architect.py`
    - Use LLM to convert topic map into structured curriculum
    - Prompt includes examples of well-designed curricula
    - Validate output against curriculum schema (Pydantic model)
    - _Requirements: 3.1, 5.2_
    - **Verification:** Generate curriculum, verify JSON schema valid and prerequisites ordered

  - [ ] 7.3 Implement SPEC phase document generation
    - Auto-generate `requirements.md` from curriculum and program description
    - Auto-generate `design.md` with architecture, data models, and lesson structure
    - Auto-generate `tasks.md` with implementation checklist
    - Save spec documents to `.kiro/specs/{course-id}/` directory
    - _Requirements: 2.6_
    - **Verification:** Run SPEC phase, verify all three documents created with valid content

- [ ] 8. Checkpoint - Research and Curriculum Working
  - Run orchestrator through UNDERSTAND → SPEC phases
  - Verify research generates topic map with citations
  - Verify curriculum has correct structure (seasons, lessons, prerequisites)
  - Verify spec documents auto-generated
  - Manually review generated curriculum for a known topic (e.g., "Git")
  - Ensure all tests pass, ask the user if questions arise

- [ ] 9. Script Generation (EXECUTE Phase - Part 1)
  - [x] 9.1 Implement lesson script template system
    - Create `ddi_ai/templates/lesson_scripts/` with markdown templates
    - Templates include: title card, concept explanation, demo, exercise, summary
    - Support variable substitution (lesson title, code examples, etc.)
    - Create template selector based on lesson type (intro, hands-on, theory)
    - _Requirements: 3.4_
    - **Verification:** Render template with sample data, verify markdown output correct

  - [ ] 9.2 Implement Scriptwriter sub-agent
    - Create `ddi_ai/agents/scriptwriter.py`
    - Generate lesson scripts from curriculum + topic research
    - Use RAG to retrieve relevant research for each lesson
    - Follow script template structure
    - Include timestamps for shot boundaries (slide vs screen capture)
    - Add code examples and terminal command sequences
    - _Requirements: 5.3_
    - **Verification:** Generate script for one lesson, verify it matches template and includes code examples

  - [ ] 9.3 Implement parallel script generation
    - Use Celery task queue for parallel script generation
    - Create one Celery task per lesson
    - Orchestrator dispatches all script tasks, waits for completion
    - Store generated scripts in course output directory
    - _Requirements: 2.8, 5.14_
    - **Verification:** Generate scripts for 10 lessons, verify all complete within reasonable time

- [ ] 10. Voice Enrollment Foundation (Microphone Path)
  - [ ] 10.1 Create Voice Studio frontend skeleton
    - Create React app with TypeScript and TailwindCSS
    - Set up routing: `/enroll/microphone`, `/enroll/upload`, `/profiles`
    - Create layout with navigation and brand styling
    - Add authentication placeholder (to be implemented later)
    - _Requirements: 6.1_
    - **Verification:** `npm run dev` starts app, can navigate to enrollment pages

  - [ ] 10.2 Implement microphone capture UI
    - Create `VoiceEnrollmentMicrophone` component
    - Request microphone permission via getUserMedia
    - Display device selector for available microphones
    - Implement live input level meter with VU bar
    - Add clipping and noise warnings
    - Create recording prompt list (10-15 prompts covering varied phonemes)
    - Add progress bar showing completion percentage
    - _Requirements: 6.1, 6.2, 6.3, 6.4, 6.5, 6.6, 6.10_
    - **Verification:** Test in browser, verify microphone captures audio and level meter updates in real-time

  - [ ] 10.3 Implement audio recording and chunking
    - Use MediaRecorder API to capture audio in WebM/Opus format
    - Record each prompt separately (start/stop for each)
    - Allow one-click retry per prompt
    - Convert audio to WAV using Web Audio API before upload
    - Display recording duration and quality estimate
    - _Requirements: 6.1, 6.7_
    - **Verification:** Record 5 prompts, verify WAV files generated correctly

  - [ ] 10.4 Implement consent capture and digital signature
    - Create consent form with clear terms (voice usage scope, expiry, revocation rights)
    - Add digital signature canvas (signature pad)
    - Store consent signature with timestamp
    - Link consent to voice profile
    - _Requirements: 11.1, 11.2_
    - **Verification:** Sign consent form, verify signature stored in database

- [ ] 11. Voice Engine Backend (Basic Synthesis)
  - [ ] 11.1 Implement voice provider interface and adapter pattern
    - Create `ddi_ai/voice_engine/providers/base.py` with `VoiceProvider` abstract class
    - Define methods: `clone_voice()`, `synthesize()`, `synthesize_streaming()`
    - Create provider registry for dynamic loading
    - _Requirements: 9.1, 9.2_
    - **Verification:** Instantiate base provider, verify interface methods defined

  - [ ] 11.2 Implement ElevenLabs provider adapter
    - Create `ddi_ai/voice_engine/providers/elevenlabs.py`
    - Implement instant voice cloning via ElevenLabs API
    - Implement text synthesis with SSML support
    - Handle API errors and rate limiting
    - _Requirements: 9.2, 9.6_
    - **Verification:** Clone voice with sample audio, synthesize "Hello world", verify MP3 generated

  - [ ] 11.3 Implement audio preprocessing pipeline
    - Create `ddi_ai/voice_engine/preprocessing.py`
    - Add audio denoising using noisereduce library
    - Add silence trimming using librosa
    - Add loudness normalization to -16 LUFS using pyloudnorm
    - Add voice activity detection (VAD) using webrtcvad or silero-vad
    - _Requirements: 7.2, 7.3_
    - **Verification:** Process noisy audio sample, verify cleaned output has reduced noise floor

  - [ ] 11.4 Implement voice enrollment workflow (backend)
    - Create `POST /api/voice/enroll/microphone` endpoint in FastAPI
    - Receive audio chunks from frontend
    - Apply preprocessing pipeline
    - Call voice provider `clone_voice()` method
    - Store voice profile in database with consent record
    - Return profile ID and quality score
    - _Requirements: 6.1, 6.8, 8.2_
    - **Verification:** Upload audio via API, verify voice profile created in database

- [ ] 12. Checkpoint - Voice Enrollment MVP Working
  - Complete microphone enrollment flow end-to-end
  - Record voice sample in UI (3-5 minutes)
  - Verify preprocessing improves audio quality
  - Verify voice cloned successfully via ElevenLabs
  - Test synthesis with cloned voice, verify output sounds similar to input
  - Ensure all tests pass, ask the user if questions arise

- [ ] 13. Voice Synthesis Integration with Course Generation
  - [ ] 13.1 Implement Voice Producer sub-agent
    - Create `ddi_ai/agents/voice_producer.py`
    - Accept lesson script and voice profile as input
    - Split script into narration chunks (by shot boundaries)
    - Call voice engine synthesize for each chunk
    - Stitch chunks together with crossfades for continuity
    - Save final narration as WAV file
    - _Requirements: 5.6, 9.6, 9.7_
    - **Verification:** Generate narration for one lesson script, verify WAV file plays correctly

  - [ ] 13.2 Implement pronunciation dictionary
    - Create `ddi_ai/voice_engine/pronunciation.py`
    - Load JSON dictionary mapping technical terms to phonetic spellings
    - Apply dictionary replacements before synthesis
    - Support per-course custom dictionaries
    - _Requirements: 9.7_
    - **Verification:** Synthesize "kubectl" and "Nginx", verify correct pronunciation

  - [ ] 13.3 Integrate Voice Producer into EXECUTE phase
    - Update orchestrator EXECUTE phase to dispatch voice synthesis tasks
    - Run voice synthesis in parallel with other tasks (sandbox creation, thumbnail generation)
    - Store synthesized audio files in course output directory
    - Add progress tracking for narration generation
    - _Requirements: 2.8, 5.6_
    - **Verification:** Run full course generation, verify all lesson narrations synthesized

- [ ] 14. Voice Quality Verification
  - [ ] 14.1 Implement speaker similarity verification
    - Create `ddi_ai/voice_engine/quality.py` with `VoiceQualityChecker` class
    - Compute speaker embeddings using resemblyzer or ECAPA-TDNN
    - Calculate cosine similarity between enrollment embedding and synthesized audio
    - Flag audio if similarity < 0.80
    - _Requirements: 10.1, 10.2_
    - **Verification:** Test with same-speaker and different-speaker audio, verify similarity scores correct

  - [ ] 14.2 Implement ASR-based transcription verification
    - Integrate faster-whisper for local ASR
    - Transcribe synthesized audio and compare to original script
    - Calculate Word Error Rate (WER)
    - Flag audio if WER > 3%
    - _Requirements: 10.3, 10.4_
    - **Verification:** Synthesize text, transcribe, verify WER < 3%

  - [ ] 14.3 Implement artifact detection
    - Detect audio clicks using spectral analysis
    - Detect long silences (> 3 seconds)
    - Detect volume jumps using RMS level changes
    - Detect truncated words (audio cuts off mid-word)
    - _Requirements: 10.5_
    - **Verification:** Create test audio with known artifacts, verify detection works

  - [ ] 14.4 Integrate quality checks into voice synthesis workflow
    - Run quality checks after each narration synthesis
    - Auto-retry synthesis if quality check fails (up to 3 times)
    - Log quality metrics for each lesson
    - Generate quality report at end of course generation
    - _Requirements: 10.5, 10.8_
    - **Verification:** Synthesize narration, verify quality report shows all checks passed

- [ ] 15. Checkpoint - Voice Pipeline Complete
  - Generate complete narration for a 3-lesson course
  - Verify all narration files pass quality checks (similarity ≥ 0.80, WER ≤ 3%)
  - Verify pronunciation dictionary applied correctly
  - Listen to generated narration, confirm voice sounds natural and accurate
  - Ensure all tests pass, ask the user if questions arise

- [ ] 16. Sandbox Infrastructure
  - [ ] 16.1 Implement Docker-based sandbox manager
    - Create `ddi_ai/sandbox/manager.py` with `SandboxManager` class
    - Implement `create_sandbox()` that pulls Docker image, applies resource limits, starts container
    - Implement `teardown_sandbox()` that stops container and removes volumes
    - Add TTL-based auto-cleanup (default 60 minutes)
    - Create isolated Docker network for each sandbox
    - _Requirements: 4.3, 16.1, 16.2_
    - **Verification:** Create sandbox, verify container running with resource limits, verify auto-cleanup after TTL

  - [ ] 16.2 Implement sandbox starter files and validation
    - Create `ddi_ai/sandbox/templates/` with starter files for common environments (Docker, Python, Node, etc.)
    - Implement file mounting into sandbox containers
    - Create `validators/` directory with executable validation scripts
    - Implement `validate_completion()` that runs validator inside sandbox and parses JSON result
    - _Requirements: 16.3, 16.4_
    - **Verification:** Create sandbox with starter files, verify files accessible inside container

  - [ ] 16.3 Implement Sandbox Builder sub-agent
    - Create `ddi_ai/agents/sandbox_builder.py`
    - Generate sandbox specification JSON from lesson script
    - Identify practice tasks and create corresponding validators
    - Write validator bash scripts that check real state (files, processes, commands)
    - _Requirements: 5.5_
    - **Verification:** Generate sandbox spec for a "Docker basics" lesson, verify spec includes tasks and validators

- [ ] 17. Demo Engineering (Screen Capture for Videos)
  - [ ] 17.1 Implement command execution in sandboxes with capture
    - Create `ddi_ai/demo/executor.py`
    - Execute shell commands inside sandbox containers via Docker exec
    - Capture stdout/stderr output
    - Record terminal session using asciinema
    - Add timing information for synchronization with narration
    - _Requirements: 4.3_
    - **Verification:** Execute "docker run hello-world" in sandbox, verify terminal recording generated

  - [ ] 17.2 Implement browser automation for web demos
    - Set up Playwright with Docker
    - Create `ddi_ai/demo/browser.py` for browser automation
    - Navigate to URLs, click elements, fill forms based on script instructions
    - Record video of browser session
    - Capture screenshots at key moments
    - _Requirements: 4.6_
    - **Verification:** Automate "navigate to Docker Hub, search for nginx", verify video recorded

  - [ ] 17.3 Implement Demo Engineer sub-agent
    - Create `ddi_ai/agents/demo_engineer.py`
    - Parse lesson script to extract demo commands
    - Execute commands in sandbox with screen capture
    - Store terminal recordings and browser videos
    - Generate shot list with timings for video pipeline
    - _Requirements: 5.4_
    - **Verification:** Generate demo for a lesson, verify terminal recordings and screenshots created

- [ ] 18. Checkpoint - Sandbox and Demo System Working
  - Create sandbox for a "Git Basics" lesson
  - Execute demo commands (git init, git add, git commit)
  - Verify terminal recording captured correctly
  - Verify validators can check task completion
  - Test browser automation for a web-based demo
  - Ensure all tests pass, ask the user if questions arise

- [ ] 19. Video Rendering Pipeline (MVP)
  - [ ] 19.1 Implement slide rendering with Remotion
    - Set up Remotion project in `ddi_ai/video_pipeline/remotion/`
    - Create slide templates: title card, code highlight, concept explanation, outro
    - Implement brand kit application (colors, fonts, logo)
    - Render slides to MP4 using Remotion CLI
    - _Requirements: 17.1, 17.2_
    - **Verification:** Render title card slide, verify MP4 generated with correct branding

  - [ ] 19.2 Implement screen capture integration
    - Create `ddi_ai/video_pipeline/compositor.py`
    - Convert asciinema recordings to MP4 using asciinema2gif or agg
    - Merge browser automation videos with terminal recordings
    - Synchronize with narration timeline
    - _Requirements: 17.1_
    - **Verification:** Compose video with terminal recording + narration, verify sync correct

  - [ ] 19.3 Implement video composition and encoding
    - Use FFmpeg to composite slides, screen captures, and narration
    - Add captions using WebVTT format burned in with FFmpeg
    - Add background music (ducked during narration)
    - Encode to H.264 MP4 (1080p, 30fps, CRF 23)
    - Normalize audio loudness to -16 LUFS
    - _Requirements: 17.3, 17.4, 17.5_
    - **Verification:** Render complete lesson video, verify quality, captions, and audio levels

  - [ ] 19.4 Implement Video Producer sub-agent
    - Create `ddi_ai/agents/video_producer.py`
    - Accept lesson script, narration, and demo recordings as input
    - Generate shot list with timings
    - Orchestrate rendering pipeline: slides → screen captures → composition
    - Store final MP4 in course output directory
    - _Requirements: 5.8_
    - **Verification:** Generate video for complete lesson, verify MP4 plays correctly with all elements

- [ ] 20. Thumbnail and Asset Generation
  - [ ] 20.1 Integrate image generation API
    - Create `ddi_ai/image/generator.py` with Replicate API integration
    - Support Stable Diffusion and FLUX models
    - Generate thumbnails from lesson title and description
    - Apply brand kit styling constraints in prompts
    - _Requirements: 4.9_
    - **Verification:** Generate thumbnail for "Introduction to Docker", verify image quality and branding

  - [ ] 20.2 Implement Thumbnail Designer sub-agent
    - Create `ddi_ai/agents/thumbnail_designer.py`
    - Generate thumbnail prompt from lesson metadata
    - Call image generation API
    - Post-process images (resize, crop, add text overlays)
    - Generate both promo thumbnail (16:9) and social thumbnail (1:1)
    - _Requirements: 5.9_
    - **Verification:** Generate thumbnails for 5 lessons, verify consistent branding

- [ ] 21. Checkpoint - Video Pipeline MVP Complete
  - Render complete video for one lesson (slides + screen capture + narration)
  - Verify video quality, audio sync, and caption accuracy
  - Generate thumbnail for lesson
  - Manually review rendered video for quality
  - Ensure all tests pass, ask the user if questions arise

- [ ] 22. Interactive Widgets and Assessments
  - [ ] 22.1 Implement quiz generation
    - Create `ddi_ai/assessment/quiz_generator.py`
    - Generate multiple-choice questions from lesson content
    - Include 1-2 code-based questions per lesson
    - Generate season quizzes (10 questions, 80% pass threshold)
    - Store quizzes as JSON files
    - _Requirements: 3.2_
    - **Verification:** Generate quiz for a lesson, verify questions relevant and varied

  - [ ] 22.2 Implement interactive widget specifications
    - Create `ddi_ai/interactive/widget_specs.py`
    - Define widget types: code editor, fill-in-blank, drag-drop, terminal emulator
    - Generate widget specifications from lesson scripts
    - Store specifications as JSON for frontend rendering
    - _Requirements: 5.10_
    - **Verification:** Generate widget spec for a code exercise, verify JSON schema valid

  - [ ] 22.3 Implement Assessment Designer sub-agent
    - Create `ddi_ai/agents/assessment_designer.py`
    - Generate quizzes, projects, and capstone specifications
    - Ensure coverage of all learning outcomes
    - Create reference solutions for code exercises
    - _Requirements: 5.11_
    - **Verification:** Generate assessment for a season, verify covers all lessons

- [ ] 23. RAG Store Implementation
  - [ ] 23.1 Implement document chunking and embedding
    - Create `ddi_ai/rag/chunker.py` using LangChain RecursiveCharacterTextSplitter
    - Chunk research documents, scripts, transcripts into 500-token segments
    - Generate embeddings using OpenAI text-embedding-3-small
    - Store embeddings in PostgreSQL with pgvector
    - _Requirements: 4.7_
    - **Verification:** Chunk and embed sample document, verify vectors stored in database

  - [ ] 23.2 Implement semantic search
    - Create `ddi_ai/rag/store.py` with `RAGStore` class
    - Implement `search()` method using vector cosine similarity
    - Add metadata filtering (course ID, document type)
    - Add reranking using cross-encoder for improved relevance
    - _Requirements: 4.7_
    - **Verification:** Search for "Docker networking", verify relevant chunks returned

  - [ ] 23.3 Integrate RAG into sub-agents
    - Update Scriptwriter to retrieve research via RAG before generating scripts
    - Update Curriculum Architect to search for prerequisite relationships
    - Cache RAG results during course generation to avoid redundant queries
    - _Requirements: 4.7_
    - **Verification:** Generate script with RAG, verify retrieved context included

- [ ] 24. Quality Assurance and Verification (VERIFY Phase)
  - [ ] 24.1 Implement content coverage checker
    - Create `ddi_ai/qa/coverage.py`
    - Verify every learning outcome has corresponding lesson content
    - Verify every lesson has video, script, and narration
    - Verify every season has quiz and project
    - _Requirements: 3.5, 2.9_
    - **Verification:** Run coverage check on incomplete course, verify missing items detected

  - [ ] 24.2 Implement technical accuracy checker
    - Create `ddi_ai/qa/accuracy.py`
    - Use LLM to review scripts for factual errors
    - Cross-reference code examples with official documentation
    - Flag outdated information (e.g., deprecated APIs)
    - _Requirements: 2.9_
    - **Verification:** Run accuracy check on a lesson, verify errors flagged

  - [ ] 24.3 Implement accessibility compliance checker
    - Create `ddi_ai/qa/accessibility.py`
    - Verify all videos have captions
    - Verify captions meet WCAG 2.1 AA standards (accuracy, timing)
    - Check color contrast in slides
    - Verify screen reader compatibility hints in interactive widgets
    - _Requirements: 2.9_
    - **Verification:** Run accessibility check, verify WCAG compliance

  - [ ] 24.4 Implement QA Critic sub-agent
    - Create `ddi_ai/agents/qa_critic.py`
    - Run all quality gate checks (coverage, accuracy, voice fidelity, accessibility)
    - Generate quality report with pass/fail for each gate
    - Flag content for human review if any gate fails
    - _Requirements: 5.12, 2.9_
    - **Verification:** Run QA on complete course, verify all gates pass

- [ ] 25. Checkpoint - Quality Verification Complete
  - Run VERIFY phase on a complete course
  - Verify coverage checker detects missing content
  - Verify accuracy checker flags factual errors
  - Verify accessibility checker validates captions
  - Review generated quality report
  - Ensure all tests pass, ask the user if questions arise

- [ ] 26. Publishing and Delivery (DELIVER Phase)
  - [ ] 26.1 Implement course packaging
    - Create `ddi_ai/publisher/packager.py`
    - Package all course assets (videos, scripts, thumbnails, quizzes) into structured directory
    - Generate `course.json` manifest with metadata and asset paths
    - Create course landing page HTML/markdown
    - Generate course trailer video (highlights from lessons)
    - _Requirements: 1.2, 1.3, 2.10_
    - **Verification:** Package course, verify directory structure matches expected format

  - [ ] 26.2 Implement asset upload to storage
    - Create `ddi_ai/publisher/uploader.py`
    - Upload videos, thumbnails, audio to S3/MinIO
    - Generate signed URLs with expiry
    - Update `course.json` with storage URLs
    - _Requirements: 2.10_
    - **Verification:** Upload course assets, verify accessible via URLs

  - [ ] 26.3 Implement Publisher sub-agent
    - Create `ddi_ai/agents/publisher.py`
    - Package course, upload to storage, generate landing page
    - Send notification (email, Slack, webhook) when course ready
    - Create summary report: what was built, what needs human review
    - _Requirements: 5.13, 2.10, 4.16_
    - **Verification:** Run DELIVER phase, verify course published and notification sent

- [ ] 27. CLI Interface
  - [ ] 27.1 Implement CLI commands
    - Create `ddi_ai/cli/main.py` using Click or Typer
    - Implement `generate` command: `ddi_ai generate --program "Docker" --voice-profile <id>`
    - Implement `resume` command: `ddi_ai resume --run-id <id> --from-phase <phase>`
    - Implement `list` command: `ddi_ai list courses|voices|runs`
    - Add rich progress bars and status updates using Rich library
    - _Requirements: 1.1_
    - **Verification:** Run `ddi_ai generate --program "Git Basics"`, verify completes successfully

  - [ ] 27.2 Implement mode flags (auto, review, plan)
    - Add `--mode` flag to `generate` command
    - **auto mode:** No approval, runs straight through all phases
    - **review mode:** Pauses at SPEC and VERIFY phases for user approval
    - **plan mode:** Stops after SPEC phase, does not execute
    - _Requirements: 2.7_
    - **Verification:** Run with each mode, verify correct behavior

- [ ] 28. Web UI (FastAPI Backend)
  - [ ] 28.1 Implement REST API endpoints
    - Create `ddi_ai/api/main.py` with FastAPI
    - Implement endpoints:
      - `POST /api/courses/generate` - Start course generation
      - `GET /api/courses/{id}` - Get course details
      - `GET /api/courses/{id}/status` - Get generation progress
      - `POST /api/voices/enroll` - Enroll voice
      - `GET /api/voices` - List voice profiles
      - `GET /api/runs` - List generation runs
    - Add WebSocket endpoint for real-time progress updates
    - _Requirements: 1.1_
    - **Verification:** Start API server, test endpoints with curl/Postman

  - [ ] 28.2 Implement authentication and authorization
    - Add JWT-based authentication
    - Implement user registration and login
    - Add role-based access control (admin, lecturer, student)
    - Secure voice profile access (users can only access their own profiles)
    - _Requirements: 11.4_
    - **Verification:** Create user, login, verify JWT token issued and validated

- [ ] 29. Web UI (React Frontend)
  - [ ] 29.1 Implement course creation form
    - Create React component for course generation
    - Input: program name, level, language, voice profile selector
    - Add mode selector (auto, review, plan)
    - Display real-time progress using WebSocket
    - Show phase transitions and current task
    - _Requirements: 1.1_
    - **Verification:** Submit form, verify course generation starts and progress updates display

  - [ ] 29.2 Implement course viewer
    - Create course listing page
    - Create course detail page with video player
    - Display curriculum (seasons, lessons)
    - Add quiz and interactive widget rendering
    - Implement sandbox access (embed xterm.js terminal)
    - _Requirements: 1.3_
    - **Verification:** Navigate to generated course, verify videos play and curriculum displays

  - [ ] 29.3 Implement voice profile management UI
    - Create voice profile listing page
    - Add edit/delete actions
    - Display voice quality score and enrollment date
    - Add consent history viewer
    - _Requirements: 8.4, 8.5_
    - **Verification:** View voice profiles, verify CRUD operations work

- [ ] 30. Checkpoint - End-to-End System Working
  - Complete full course generation from Web UI
  - Enroll voice via microphone
  - Generate course for "Python Basics" in review mode
  - Review and approve spec
  - Wait for course completion
  - View generated course in Web UI
  - Test sandbox for one lesson
  - Take quiz and verify scoring
  - Ensure all tests pass, ask the user if questions arise

- [ ] 31. Advanced Features and Optimization
  - [ ] 31.1 Implement SCOPE CHECK phase
    - Add concept ambiguity detection (e.g., "Java" vs "JavaScript")
    - Generate clarifying questions when ambiguity detected
    - Allow max 1 question per generation
    - Store clarification in generation run state
    - _Requirements: 2.2, 2.3_
    - **Verification:** Test with ambiguous program name, verify clarification prompt

  - [ ] 31.2 Implement voice upload enrollment path
    - Add file upload UI in Voice Studio
    - Support WAV, MP3, M4A, FLAC, OGG, MP4 formats
    - Implement backend preprocessing: decode → denoise → diarization → VAD → clip
    - Display clip review UI for approval before training
    - _Requirements: 7.1, 7.2, 7.3, 7.4, 7.5, 7.6, 7.8_
    - **Verification:** Upload audio file, verify processing completes and clips extracted

  - [ ] 31.3 Implement self-hosted voice provider (XTTS)
    - Create `ddi_ai/voice_engine/providers/xtts.py`
    - Set up XTTS-v2 with GPU acceleration in Docker
    - Implement fine-tuning for high-fidelity mode
    - Add model caching to avoid retraining
    - _Requirements: 9.3, 9.4_
    - **Verification:** Clone voice with XTTS, verify quality comparable to ElevenLabs

  - [ ] 31.4 Implement multi-language support
    - Add language detection for uploaded audio
    - Support voice synthesis in multiple languages using same voice
    - Translate course content using LLM
    - Generate captions in multiple languages
    - _Requirements: 9.9_
    - **Verification:** Generate course in Spanish, verify narration and captions correct

  - [ ] 31.5 Implement course versioning and incremental updates
    - Add version tracking to course metadata
    - Detect outdated lessons by monitoring source documentation changes
    - Regenerate only changed lessons (not full course)
    - Maintain changelog of updates
    - _Requirements: 18.1, 18.2_
    - **Verification:** Update course curriculum, verify only affected lessons regenerated

  - [ ] 31.6 Implement caching and performance optimization
    - Cache LLM responses for identical prompts
    - Cache video renders for unchanged scripts
    - Implement parallel task execution for independent tasks
    - Add resource usage monitoring (CPU, memory, GPU)
    - Optimize Docker image sizes
    - _Requirements: 17.6, 2.8_
    - **Verification:** Regenerate course, verify cached assets reused and generation faster

- [ ] 32. Testing and Documentation
  - [ ] 32.1 Write comprehensive unit tests
    - Achieve 80% code coverage for core modules
    - Test all data models, repositories, and utility functions
    - Mock external APIs (LLM, TTS, image generation)
    - Use pytest fixtures for database and service setup
    - _Requirements: All_
    - **Verification:** `pytest tests/unit -v --cov=ddi_ai --cov-report=html` shows ≥80% coverage

  - [ ] 32.2 Write integration tests
    - Test complete workflows: voice enrollment, course generation, video rendering
    - Use Docker testcontainers for isolated database and Redis
    - Test with real API calls to external services (use test accounts)
    - Add smoke tests for critical paths
    - _Requirements: All_
    - **Verification:** `pytest tests/integration -v` passes all tests

  - [ ] 32.3 Write end-to-end tests
    - Use Playwright for UI testing
    - Test complete user journey: signup → enroll voice → generate course → view result
    - Test error scenarios (API failures, invalid inputs)
    - Add performance tests (course generation time, video rendering time)
    - _Requirements: All_
    - **Verification:** `pytest tests/e2e -v` completes full course generation successfully

  - [ ] 32.4 Write comprehensive documentation
    - Update README with architecture diagram and setup instructions
    - Create `docs/` directory with detailed guides:
      - Installation and deployment
      - API reference
      - Voice enrollment guide
      - Course generation workflow
      - Troubleshooting
    - Add inline code documentation (docstrings)
    - Create video tutorial for first-time users
    - _Requirements: All_
    - **Verification:** Follow README from scratch on clean machine, verify system works

- [ ] 33. Deployment and Production Readiness
  - [ ] 33.1 Create production Docker Compose configuration
    - Create `docker-compose.prod.yml` with production settings
    - Use environment variable substitution for secrets
    - Add health checks for all services
    - Configure resource limits and restart policies
    - Set up log aggregation
    - _Requirements: All_
    - **Verification:** Deploy with production config, verify all services healthy

  - [ ] 33.2 Implement monitoring and alerting
    - Add Prometheus metrics for service health
    - Add Grafana dashboards for visualization
    - Configure alerts for failures (course generation errors, API downtime)
    - Add performance monitoring (course generation time, video render time)
    - _Requirements: 4.16_
    - **Verification:** Trigger error condition, verify alert fires

  - [ ] 33.3 Implement backup and disaster recovery
    - Schedule daily database backups to S3
    - Implement backup of voice profiles and models
    - Document recovery procedures
    - Test restore from backup
    - _Requirements: 11.9_
    - **Verification:** Restore database from backup, verify data intact

  - [ ] 33.4 Security hardening
    - Run security audit with Bandit and Safety
    - Implement rate limiting on API endpoints
    - Add input validation and sanitization
    - Enable HTTPS with SSL certificates
    - Scan Docker images for vulnerabilities
    - _Requirements: 11.4, 11.5, 11.6_
    - **Verification:** Run security scan, verify no critical vulnerabilities

- [ ] 35. Flask/FastAPI Deployment Preparation
  - [ ] 35.1 Create production-ready FastAPI service entrypoint
    - Create `ddi_ai/api/app.py` as main FastAPI application
    - Configure CORS middleware for web UI
    - Add request logging and error handling middleware
    - Implement health check endpoint at `/health` with service status checks
    - Add API documentation at `/docs` (Swagger) and `/redoc`
    - Configure Gunicorn/Uvicorn for production serving
    - _Requirements: All API requirements_
    - **Verification:** `uvicorn ddi_ai.api.app:app --host 0.0.0.0 --port 8080`, verify `/health` returns 200

  - [ ] 35.2 Dockerize the application
    - Create `Dockerfile` with multi-stage build (build + runtime)
    - Base image: `python:3.11-slim`
    - Install system dependencies (FFmpeg, Docker CLI, etc.)
    - Copy application code and install Python dependencies
    - Set up non-root user for security
    - Expose port 8080
    - Add healthcheck instruction
    - _Requirements: All_
    - **Verification:** `docker build -t ddi-ai:latest .`, `docker run -p 8080:8080 ddi-ai:latest`, verify service accessible

  - [ ] 35.3 Create deployment configurations
    - Create `.dockerignore` to exclude unnecessary files
    - Create `gunicorn.conf.py` with worker configuration (4 workers, timeout 300s)
    - Create `requirements-prod.txt` without dev dependencies
    - Create `docker-compose.prod.yml` with production service configuration
    - Add environment variable templates (`.env.production.example`)
    - _Requirements: All_
    - **Verification:** Review configs, verify no secrets hardcoded

  - [ ] 35.4 Implement authentication and security
    - Add API key authentication for external API access
    - Implement JWT token validation for web UI requests
    - Add rate limiting (100 requests/minute per IP)
    - Configure HTTPS redirect in production
    - Add security headers (HSTS, X-Frame-Options, etc.)
    - _Requirements: 11.4, 11.5, 11.6_
    - **Verification:** Test API with invalid key, verify 401 response; verify rate limit blocks excessive requests

- [ ] 36. Cloud Deployment (Flexible Multi-Cloud)
  - [ ] 36.1 Test locally with production configuration
    - Start services with `docker compose -f docker-compose.prod.yml up`
    - Verify all environment variables loaded correctly
    - Test complete course generation workflow
    - Test API endpoints with authentication
    - Monitor resource usage (CPU, memory, GPU)
    - Check logs for errors or warnings
    - _Requirements: All_
    - **Verification:** Generate test course, verify completes successfully with production config

  - [ ] 36.2 Deploy to cloud provider (AWS/GCP/Azure/Heroku example)
    - **Option A: AWS (ECS/Fargate)**
      - Push Docker image to Amazon ECR: `aws ecr get-login-password | docker login && docker push <ecr-url>/ddi-ai:latest`
      - Create ECS task definition with environment variables
      - Deploy service to ECS cluster with load balancer
      - Configure auto-scaling (2-10 tasks based on CPU)
    - **Option B: Google Cloud Run**
      - Push to Google Container Registry: `gcloud builds submit --tag gcr.io/<project>/ddi-ai`
      - Deploy: `gcloud run deploy ddi-ai --image gcr.io/<project>/ddi-ai --platform managed --region us-central1 --allow-unauthenticated`
      - Configure minimum instances (1) and max instances (10)
    - **Option C: Azure Container Instances**
      - Push to Azure Container Registry: `az acr build --registry <registry> --image ddi-ai:latest .`
      - Deploy: `az container create --resource-group <rg> --name ddi-ai --image <registry>.azurecr.io/ddi-ai:latest --ports 8080`
    - **Option D: Heroku**
      - Login: `heroku login && heroku container:login`
      - Push: `heroku container:push web -a ddi-ai`
      - Release: `heroku container:release web -a ddi-ai`
    - **Option E: DigitalOcean App Platform**
      - Connect GitHub repo, select Dockerfile
      - Configure environment variables in dashboard
      - Deploy with auto-scaling enabled
    - _Requirements: All_
    - **Verification:** `curl https://<your-deployment-url>/health`, verify 200 response

  - [ ] 36.3 Configure DNS and SSL
    - Point custom domain to deployment (e.g., `api.desertdiamondinc.com`)
    - Configure SSL certificate (Let's Encrypt or cloud-managed)
    - Verify HTTPS works correctly
    - _Requirements: 11.7_
    - **Verification:** `curl https://api.desertdiamondinc.com/health`, verify SSL certificate valid

  - [ ] 36.4 Set up monitoring and alerting for production
    - Configure cloud-native monitoring (CloudWatch/Stackdriver/Azure Monitor)
    - Set up alerts for:
      - Service downtime (health check failures)
      - High error rate (>5% 5xx responses)
      - Slow response times (>30s p99 latency)
      - High resource usage (>80% CPU/memory)
    - Add application performance monitoring (APM) like New Relic or DataDog
    - _Requirements: 4.16_
    - **Verification:** Trigger alert condition, verify notification received

  - [ ] 36.5 Create deployment documentation
    - Document step-by-step deployment for each cloud provider
    - Create rollback procedure
    - Document environment variables and secrets management
    - Create runbook for common issues
    - _Requirements: All_
    - **Verification:** Follow deployment docs on fresh cloud account, verify works

- [ ] 37. Final Validation and Launch
  - Generate 3 complete courses across different domains (technical, language, trades)
  - Conduct user acceptance testing with real lecturers
  - Verify all quality gates pass for all courses
  - Verify performance meets targets (< 2 hours for 10-hour course)
  - Deploy to production environment
  - Create launch announcement and user onboarding materials
  - Ensure all tests pass, ask the user if questions arise

---

## Notes

**Key Testing Milestones:**
- **Checkpoint 2 (Task 2):** Verify infrastructure (Docker, database, config) before coding
- **Checkpoint 5 (Task 5):** Verify basic orchestrator loop works with state persistence
- **Checkpoint 8 (Task 8):** Verify research and curriculum generation before voice/video work
- **Checkpoint 12 (Task 12):** Verify voice enrollment and synthesis before video integration
- **Checkpoint 15 (Task 15):** Verify complete voice pipeline quality
- **Checkpoint 18 (Task 18):** Verify sandbox and demo execution before video rendering
- **Checkpoint 21 (Task 21):** Verify video rendering MVP produces watchable output
- **Checkpoint 25 (Task 25):** Verify quality gates catch errors before publishing
- **Checkpoint 30 (Task 30):** Verify complete end-to-end system works from UI
- **Deployment (Tasks 35-36):** Dockerize and deploy to cloud with production configuration
- **Final (Task 37):** Validate production readiness with real courses

**Task Dependencies:**
- Voice tasks (10-15) can run in parallel with script generation (9) and sandbox (16-18)
- Video rendering (19) depends on both narration (13) and demos (17)
- Quality verification (24) depends on all content generation being complete
- Web UI (28-29) can be developed in parallel with backend features

**Testing Strategy:**
- Test each component in isolation before integration
- Use manual testing at checkpoints to catch issues early
- Automate regression tests as features stabilize
- Defer optimization (caching, parallelization) until correctness verified

**Build Order Rationale:**
1. Infrastructure first (nothing works without it)
2. Core agent loop next (establishes control flow)
3. Content generation (research, curriculum, scripts) before media (voice, video)
4. Voice before video (video depends on narration)
5. Quality gates before publishing (catch errors early)
6. UI last (backend must be stable first)

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["1.2", "1.3"] },
    { "id": 2, "tasks": ["3.1"] },
    { "id": 3, "tasks": ["3.2", "4.1"] },
    { "id": 4, "tasks": ["4.2", "4.3"] },
    { "id": 5, "tasks": ["6.1", "6.2"] },
    { "id": 6, "tasks": ["6.3", "7.1"] },
    { "id": 7, "tasks": ["7.2"] },
    { "id": 8, "tasks": ["7.3", "9.1"] },
    { "id": 9, "tasks": ["9.2"] },
    { "id": 10, "tasks": ["9.3", "10.1"] },
    { "id": 11, "tasks": ["10.2", "11.1"] },
    { "id": 12, "tasks": ["10.3", "11.2"] },
    { "id": 13, "tasks": ["10.4", "11.3"] },
    { "id": 14, "tasks": ["11.4", "13.1"] },
    { "id": 15, "tasks": ["13.2", "16.1"] },
    { "id": 16, "tasks": ["13.3", "16.2"] },
    { "id": 17, "tasks": ["14.1", "16.3"] },
    { "id": 18, "tasks": ["14.2", "17.1"] },
    { "id": 19, "tasks": ["14.3", "17.2"] },
    { "id": 20, "tasks": ["14.4", "17.3", "19.1"] },
    { "id": 21, "tasks": ["19.2"] },
    { "id": 22, "tasks": ["19.3"] },
    { "id": 23, "tasks": ["19.4", "20.1"] },
    { "id": 24, "tasks": ["20.2", "22.1"] },
    { "id": 25, "tasks": ["22.2", "23.1"] },
    { "id": 26, "tasks": ["22.3", "23.2"] },
    { "id": 27, "tasks": ["23.3", "24.1"] },
    { "id": 28, "tasks": ["24.2", "24.3"] },
    { "id": 29, "tasks": ["24.4", "26.1"] },
    { "id": 30, "tasks": ["26.2", "27.1"] },
    { "id": 31, "tasks": ["26.3", "27.2", "28.1"] },
    { "id": 32, "tasks": ["28.2", "29.1"] },
    { "id": 33, "tasks": ["29.2", "29.3"] },
    { "id": 34, "tasks": ["31.1", "31.2", "31.3"] },
    { "id": 35, "tasks": ["31.4", "31.5"] },
    { "id": 36, "tasks": ["31.6", "32.1"] },
    { "id": 37, "tasks": ["32.2"] },
    { "id": 38, "tasks": ["32.3", "32.4"] },
    { "id": 39, "tasks": ["33.1"] },
    { "id": 40, "tasks": ["33.2", "33.3", "33.4"] },
    { "id": 41, "tasks": ["35.1"] },
    { "id": 42, "tasks": ["35.2", "35.3"] },
    { "id": 43, "tasks": ["35.4", "36.1"] },
    { "id": 44, "tasks": ["36.2"] },
    { "id": 45, "tasks": ["36.3", "36.4"] },
    { "id": 46, "tasks": ["36.5"] }
  ]
}
```
