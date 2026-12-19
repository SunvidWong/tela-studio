CREATE TABLE series (
 id TEXT PRIMARY KEY, name TEXT, width INTEGER DEFAULT 1376, height INTEGER DEFAULT 768,
 frame_count INTEGER DEFAULT 294, fps REAL DEFAULT 24,
 audio_policy TEXT NOT NULL DEFAULT 'native' CHECK(audio_policy IN ('native','native_music_off','external_dub'))
);
CREATE TABLE episode (id TEXT PRIMARY KEY, series_id TEXT NOT NULL REFERENCES series, status TEXT DEFAULT 'planned');
CREATE TABLE shot (id TEXT PRIMARY KEY, episode_id TEXT NOT NULL REFERENCES episode, status TEXT DEFAULT 'planned', storyboard_json TEXT);
CREATE TABLE episode_cut (
 id TEXT PRIMARY KEY, episode_id TEXT NOT NULL REFERENCES episode, render_ids_json TEXT DEFAULT '[]',
 tracks_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(tracks_json)), version INTEGER DEFAULT 1,
 status TEXT DEFAULT 'draft', approved_by TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE prompt_task (
 id TEXT PRIMARY KEY, shot_id TEXT NOT NULL REFERENCES shot, type TEXT NOT NULL, prompt TEXT,
 source TEXT, skill_version TEXT, nonce TEXT UNIQUE, signature TEXT, validation_json TEXT,
 author_agent TEXT, provider TEXT, model TEXT, request_id TEXT, status TEXT NOT NULL DEFAULT 'open',
 lease_token TEXT, lease_owner TEXT, lease_expires_at REAL, heartbeat_at REAL,
 expected_version INTEGER NOT NULL DEFAULT 1, created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX prompt_queue ON prompt_task(status,lease_expires_at);
CREATE TABLE render (id TEXT PRIMARY KEY, shot_id TEXT REFERENCES shot, prompt_id TEXT REFERENCES prompt_task, version INTEGER, path TEXT, status TEXT);
CREATE TABLE review (
 id TEXT PRIMARY KEY, subject_type TEXT CHECK(subject_type IN ('prompt','render','cut')),
 subject_id TEXT, expected_version INTEGER, gate TEXT CHECK(gate IN ('Q0','Q1','Q1a','Q2','Q3')),
 verdict TEXT, reason TEXT, tags TEXT, evidence_json TEXT, reviewer TEXT, confidence REAL, created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE job (
 id TEXT PRIMARY KEY, series_id TEXT REFERENCES series, type TEXT, target TEXT, priority INTEGER DEFAULT 0,
 status TEXT DEFAULT 'queued', lease_token TEXT, lease_expires_at REAL, heartbeat_at REAL, retry_count INTEGER DEFAULT 0,
 idempotency_key TEXT UNIQUE, error TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP, started_at TEXT, finished_at TEXT
);
CREATE TABLE event (
 cursor INTEGER PRIMARY KEY AUTOINCREMENT, series_id TEXT, type TEXT NOT NULL, target TEXT,
 payload_json TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE idempotency (
 scope TEXT, key TEXT, content_hash TEXT NOT NULL, response_json TEXT NOT NULL, status INTEGER NOT NULL,
 created_at TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(scope,key)
);
CREATE TABLE api_key (
 id TEXT PRIMARY KEY, key_hash TEXT UNIQUE NOT NULL, agent_name TEXT NOT NULL, scopes TEXT NOT NULL,
 series_scope TEXT, rate_limit INTEGER DEFAULT 60, daily_write_limit INTEGER DEFAULT 1000,
 minute INTEGER, hits INTEGER DEFAULT 0, day INTEGER, writes INTEGER DEFAULT 0,
 last_ip TEXT, last_used_at REAL, status TEXT DEFAULT 'active'
);
CREATE TABLE provider_account (id TEXT PRIMARY KEY, provider TEXT, base_url TEXT, secret_ref TEXT, enabled INTEGER DEFAULT 0, models_json TEXT);
CREATE TABLE model_route (id TEXT PRIMARY KEY, task TEXT, provider_id TEXT REFERENCES provider_account, model TEXT, local_only INTEGER DEFAULT 1, version INTEGER DEFAULT 1);
CREATE TABLE provider_call (
 id TEXT PRIMARY KEY, provider TEXT, model TEXT, request_id TEXT, series_id TEXT, task TEXT,
 content_hash TEXT, data_types_json TEXT, cost REAL, status TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE gpu_lease (
 id TEXT PRIMARY KEY, job_type TEXT, target TEXT, vram_mb INTEGER, mode TEXT, preemptible INTEGER,
 state TEXT, lease_token TEXT UNIQUE, lease_expires_at REAL, heartbeat_at REAL, created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE approval_request (id TEXT PRIMARY KEY, type TEXT, target TEXT, requested_by TEXT, status TEXT DEFAULT 'pending', decided_by TEXT, reason TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE voice_profile (id TEXT PRIMARY KEY, name TEXT, provider TEXT, consent_hash TEXT, consent_scope TEXT, expires_at TEXT, revoked_at TEXT, status TEXT);
CREATE TABLE audio_asset (id TEXT PRIMARY KEY, type TEXT, version INTEGER, path TEXT, voice_id TEXT REFERENCES voice_profile, license_status TEXT DEFAULT 'unverified', status TEXT);
CREATE TABLE dubbing_job (id TEXT PRIMARY KEY, episode_id TEXT REFERENCES episode, script_version INTEGER, language TEXT, voice_map_json TEXT, status TEXT, output_id TEXT REFERENCES audio_asset);
CREATE TABLE dataset (id TEXT PRIMARY KEY, manifest_path TEXT, status TEXT);
CREATE TABLE dataset_item (id TEXT PRIMARY KEY, dataset_id TEXT REFERENCES dataset, asset_id TEXT, source_review_id TEXT REFERENCES review);
CREATE TABLE training_job (id TEXT PRIMARY KEY, dataset_id TEXT REFERENCES dataset, env_lock TEXT, config_json TEXT, status TEXT);
CREATE TABLE skill (id TEXT PRIMARY KEY, name TEXT, semver TEXT, training_job_id TEXT REFERENCES training_job, trigger_word TEXT, recommended_strength REAL, compatible_engine_versions TEXT, status TEXT);
