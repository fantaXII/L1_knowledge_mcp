"""cases.db / search.db DDL (spec §3.2)."""
from pathlib import Path

from db.connection import connect

CASES_DDL = """
CREATE TABLE IF NOT EXISTS cases (
  id INTEGER PRIMARY KEY,
  origin TEXT NOT NULL CHECK (origin IN ('jira','pr','log')),
  title TEXT NOT NULL,
  problem TEXT, root_cause TEXT, solution TEXT,
  first_guess TEXT,
  fix_ref TEXT, module TEXT, feature TEXT,
  files TEXT, functions TEXT, log_text TEXT, test_case TEXT,
  input_hash TEXT,
  active INTEGER NOT NULL DEFAULT 1,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS case_sources (
  ref TEXT NOT NULL,                              -- PROJ-101, pr:modem#55, p4:1234567, log:req-1
  case_id INTEGER NOT NULL REFERENCES cases(id),
  role TEXT NOT NULL CHECK (role IN ('origin','duplicate')),
  symptom TEXT, log_text TEXT,
  PRIMARY KEY (ref, role)                         -- 한 ref: 자기 사례(origin) 1행 + 원본 연결(duplicate) 1행
);
CREATE TABLE IF NOT EXISTS log_analyses (
  id INTEGER PRIMARY KEY,
  request_id TEXT NOT NULL UNIQUE,
  issue_key TEXT, build TEXT,
  symptom TEXT, suspected_cause TEXT, files TEXT, log_text TEXT,
  correction TEXT,
  correction_type TEXT CHECK (correction_type IN ('case','general','method')),
  created_at TEXT
);
"""

SEARCH_DDL = """
CREATE TABLE IF NOT EXISTS issues (
  key TEXT PRIMARY KEY, title TEXT, description TEXT, comments TEXT,
  status TEXT, resolution TEXT, duplicate_of TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS changes (
  ref TEXT PRIMARY KEY,                           -- pr:modem#55, p4:1234567
  title TEXT, body TEXT, branch TEXT,
  state TEXT NOT NULL CHECK (state IN ('open','merged','closed')),
  updated_at TEXT,
  merge_sha TEXT,
  is_revert INTEGER NOT NULL DEFAULT 0,
  reverted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS commits (
  sha TEXT PRIMARY KEY, change_ref TEXT, message TEXT, committed_at TEXT,
  reverted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS commit_files (
  sha TEXT, path TEXT, module TEXT, PRIMARY KEY (sha, path)
);
CREATE TABLE IF NOT EXISTS issue_links (
  issue_key TEXT, change_ref TEXT, PRIMARY KEY (issue_key, change_ref)
);
CREATE TABLE IF NOT EXISTS sync_state (
  source TEXT PRIMARY KEY,                        -- jira, github:<repo>, perforce
  last_success_at TEXT, last_error TEXT
);
CREATE TABLE IF NOT EXISTS case_checks (
  ref TEXT PRIMARY KEY,                           -- "사례 아님"으로 판정한 JIRA 없는 PR
  input_hash TEXT, result TEXT
);
CREATE TABLE IF NOT EXISTS identifiers (
  value TEXT, section_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_identifier ON identifiers(value);
CREATE VIRTUAL TABLE IF NOT EXISTS sections USING fts5(
  title, body, page UNINDEXED, type UNINDEXED, module UNINDEXED,
  from_branch UNINDEXED, until_branch UNINDEXED, source UNINDEXED,
  tokenize = 'trigram'
);
"""


def _init(path, ddl):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    connection = connect(path)
    connection.executescript(ddl)
    return connection


def init_cases_db(path):
    """없으면 만들고 연결을 돌려준다."""
    return _init(path, CASES_DDL)


def init_search_db(path):
    return _init(path, SEARCH_DDL)
