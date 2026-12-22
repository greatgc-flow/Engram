# Engram Local AI pack

Package ID `ai` has a separate build root and version. Engram manages the
`SYSTEM/AI` installation slot. The wheel in this directory provides AI
local text generation and provider qualification. It runs independently of
ContentFlow and Engram.

- The AI pack owns local LLM inference, agent integration, memory, knowledge
  retrieval, embeddings and their provider-specific storage bindings.
- The host owns shared interpreter installation, update and recovery. ContentFlow
  owns OCR, transcription, speech synthesis and media production workflows.
- The included Hindsight check is a qualification tool. Ollama text generation uses an existing local service.
  Service provisioning and further provider qualification are separate work.

## Hindsight dependency qualification

`validation/windows-hindsight-cp314.lock.txt` pins 197 wheels for Hindsight API Slim 1.4.1
and Windows x64 CPython 3.14.11. Use a separate disposable venv and a restricted
Windows token. The [original WP0 receipt](https://github.com/greatgc-flow/Engram/actions/runs/46133472729/job/140943537909)
covers the older 186-wheel set. Refer to the current Windows provider run for
the new dependency evidence. Keep these qualification dependencies outside
the standalone application wheel.

Run from this directory after building the local AI wheel.

```powershell
& $venvPython -m pip install --no-index --find-links $wheelhouse --only-binary ':all:' --no-deps --require-hashes -r validation/windows-hindsight-cp314.lock.txt
& $venvPython -m pip install --no-index --no-deps $aiWheel
& $venvPython -m pip check
& $venvPython -I -m engram_ai hindsight check-dependencies --base $baseDirectory --venv $venvDirectory
```

The command checks runtime and environment identity, the installed distribution,
native module locations and the Hindsight help path under a Python audit hook.
Service startup, local generation and Memory/Knowledge Bank round-trips are
separate checks. The wheel excludes provider wheels, locks, model data and
workspace data.

### Disposable storage and bank recovery

The Windows provider workflow adds one hash-locked pg0-embedded 0.18.1
wheel from a separate wheelhouse after the dependency check. Run
`python -I -B validation/probe_database.py` in the disposable qualification
environment with that wheel installed. No operator DSN or bank is required.
The dependency command retains its narrower receipt. See the separate
`storage` result in the workflow for database and bank checks.

The probe starts a loopback-only temporary cluster and invokes Hindsight's
Python engine with mock LLM, chunk retention, fixed embeddings and RRF.
It retains and recalls a synthetic memory and ingests and searches a text
Knowledge Bank. It checks the document ID, passage index and text. A separate
two-vector table checks nearest-neighbor ordering under a read-only role.
The cluster administrator prepares the database and extensions. Hindsight
uses a separate login without superuser, database creation or role creation
rights. Migration temporarily needs database-level CREATE for schema setup.
After revocation, the login retains CREATE on the dedicated database's
public schema for provider indexes. This is a test configuration.

Only the logical dump crosses between phases. The source process exits and
its temporary cluster is removed before the second process initializes a
new cluster, recreates the roles with a fresh application password and runs
pg_restore. It checks the login again and repeats both reads without
ingesting or migrating. The probe requires different cluster identifiers
and matching PostgreSQL, pgvector and schema versions. The storage receipt
includes `fresh_cluster` and `restricted_login`.

Both phases run on one host. Model quality, network service operation,
production permissions and cross-host recovery need separate trials.
No database binary ships in the AI pack.

## Local Ollama text generation

Use an existing loopback Ollama server with cloud features disabled. The
default port is 11434. Ollama's [local configuration guide](https://docs.ollama.com/faq#how-do-i-disable-ollamas-cloud-features)
explains how the server disables cloud services. The pack checks the running
server's cloud status before sending any prompt. An older server without a
usable status response is refused.

```text
engram-ai ollama list-models
engram-ai ollama check-model --model NAME:TAG --model-digest SHA256
engram-ai ollama check-model --stack PATH/stack.toml --role primary
engram-ai ollama generate --model NAME:TAG --model-digest SHA256 --prompt-file prompt.txt
engram-ai ollama generate --help
```

Choose the exact name and digest from the local inventory.
The development source adds `check-model` for inventory verification only.
Use a schema 1 stack with `[models]` keys `primary` and `primary_digest` or
`light` and `light_digest`. The endpoint stays on loopback. Use `--port` to
select a different local port. Generation checks the server and digest
before reading the prompt. These checks do not establish GPU placement.

`--stdin` and `--prompt-file` inputs avoid passing prompt text as process
arguments. The input is limited to 32 KiB of UTF-8. Generation defaults to
256 output tokens, accepts a maximum of 4,096, and returns one JSON response.
The client connects directly to 127.0.0.1, ignores proxy settings and does
not follow redirects. It excludes models advertised as remote and never
requests model downloads, authentication, agent tools or attachments.

The digest identifies the inventory observed immediately before generation.
The Ollama text endpoint takes a model name, and cannot bind a tag change
atomically to this request. Use a trusted, locally managed server. The cloud
status describes server configuration and does not attest OS-level egress.
Client socket timeout and response-byte limits do not supervise server-side
work after a disconnect.

The wire paths follow [model inventory](https://docs.ollama.com/api/tags),
[text generation](https://docs.ollama.com/api/generate) and the
[server's cloud status response](https://github.com/ollama/ollama/blob/d0e848237e61ea0b4c2a66f825752103abb12b63/server/routes.go).
The fixture uses loopback HTTP. A real model and target GPU require separate evidence.

### Native processor qualification

Use the installed wheel with an existing local server and the digest from
`engram-ai ollama list-models`. Run the probe from a development checkout
with that wheel's venv Python.

```text
python -I -B packs/ai/validation/probe_ollama.py --model NAME:TAG --model-digest SHA256 --processor cpu
```

The probe uses a synthetic prompt through the installed public command. It
then reads the matching [running-model observation](https://docs.ollama.com/api/ps).
The CPU mode requires zero reported VRAM bytes. The GPU mode requires a
positive allocation. The latter measures the server's reported allocation and
allows partial GPU placement. Run on hardware under evaluation to get a GPU
receipt. A response exercises generation without establishing answer quality.

A native Linux x64 run passed with Ollama 0.40.19 and `smollm2:135m`.
The test extracted the CPU files from the SHA-256-pinned upstream bundle
into a disposable directory and staged all model blobs against manifest
digest `9077fe9d2ae1a4a41a868836b56b8163731a8fe16621397028c2c76f838c6907`.
The cloud-disabled process used only the fixture home and model store.
It reported zero VRAM bytes; the same probe with `--processor gpu` refused
the CPU execution. The tiny model returned unrelated text for the arithmetic
prompt, so this receipt covers the CPU execution path only.
