# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Planning and architecture documentation (`docs/IMPLEMENTATION_PLAN.md`, `docs/ARCHITECTURE.md`, `docs/FEATURE_TRACKER.md`, `docs/TECHNICAL_DECISIONS.md`, `docs/SECURITY_IMPLEMENTATION_PLAN.md`).
- Project foundation: `pyproject.toml`, `.gitignore`, `holiday-mode.example.yml`, `.github/workflows/ci.yml`, `.github/CODEOWNERS`, `Makefile`.
- Shared `core/` package with typed Pydantic models, strict config validation, plugin protocols & registry, text normalisation, structured JSON logging, ULID/correlation IDs, rate limiting, and AWS/GitHub client abstractions.
