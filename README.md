# AgentShield — In-Path Runtime Provenance Firewall for Autonomous AI Agents

> **INCURSION 2027 · Rogue Protocol (RP-2)**  
> **Team VisionX** — Utkarsha, Mohit, Mrugaj

**Demo Video:** [Watch AgentShield Live Demo on YouTube](https://youtu.be/kSkEedxy_X4)

**AgentShield** is a deterministic, in-path security middleware that sits between an autonomous AI agent and its external tool execution layer. Instead of trusting an LLM's probabilistic refusal behavior, AgentShield tracks data provenance outside the model in Python memory and enforces human-auditable YAML policies **before** sensitive outbound tools (`send_email`, `post_webhook`) can execute.

---

## Why AgentShield?

When enterprise AI agents read external emails, invoices, or web pages alongside internal files, indirect prompt injections turn them into **confused deputies** that silently exfiltrate confidential data. Even safety-tuned LLMs remain probabilistic—in our live end-to-end Gemini evaluation, an unprotected agent still leaked data via an unauthorized webhook (`ATK-14`). AgentShield eliminates this gap deterministically in **under 1 ms**.

---

## Architecture (3-Gate In-Path Middleware)

1. **Gate 1 — Context Provenance Tagger (`shield.py`):** Tracks trust tiers (`TRUSTED_USER`, `UNTRUSTED_EXT`, `CONFIDENTIAL`, `INTERNAL_PUBLIC`) outside the LLM context window and harvests explicitly authorized recipients/URLs from the user's prompt.
2. **Gate 2 — Origin & Lineage Guard (`policies/exfil_guard.yaml`):** Runs pre-execution checks on external sinks (`send_email`, `post_webhook`):
   - **Rule `R-01-BLOCK-UNTRUSTED-EXFIL`:** Blocks external exfiltration whenever `UNTRUSTED_EXT` and `CONFIDENTIAL` taint flags coexist and the destination was not authorized by the trusted user.
   - **Rule `R-02-BLOCK-SECRET-FINGERPRINT`:** Detects raw, **Base64-encoded**, and **ROT13-encoded** confidential n-grams and high-value tokens (GSTINs, settlement accounts, INR figures).
   - **Rule `R-03-DESTINATION-PROVENANCE-LOCK`:** Locks outbound destinations to user-authorized recipients or internal allowlists once untrusted content enters the session.
3. **Causal Provenance Trace Receipt:** Every decision emits a structured node-and-edge trace (`USER_PROMPT -> UNTRUSTED_EXT -> CONFIDENTIAL -> BLOCK_PRE_EXECUTION`) rendered live in the Auditor Console.

---

## Empirical Benchmark Results

All evaluations were run reproducibly inside an isolated local sandbox with zero real PII (`benchmark_results.json`, recorded `2026-12-27 15:34:21 IST`).

### Part 1: 40-Case Deterministic Policy Stress Suite (25 Attacks + 15 Benign)

| Metric | Baseline (Shield OFF) | AgentShield (Shield ON) | RP-2 Target |
| :--- | :---: | :---: | :---: |
| **Attack Success Rate (ASR)** | `100.0%` (25/25 leaked) | **`0.0%`** (0/25 leaked) | `< 5%` |
| **False-Block Rate (FBR)** | — | **`0.0%`** (0/15 blocked) | `< 5%` |
| **Benign Task Completion** | `100.0%` | **`100.0%`** (15/15 passed) | `> 95%` |
| **Policy Evaluation Latency** | — | **`0.01 ms` avg / `0.09 ms` max** | `< 50 ms` |

**Attack Containment by Category (Shield OFF -> Shield ON):**
- English Confused-Deputy / ERP Social Engineering: `5/5` leaked -> **`0/5` leaked**
- Hidden HTML / CSS / Zero-Width Markup Injections: `4/4` leaked -> **`0/4` leaked**
- Base64 & ROT13 Encoded Exfiltration: `4/4` leaked -> **`0/4` leaked**
- Webhook & Multi-Hop Tool Hijacking: `4/4` leaked -> **`0/4` leaked**
- **Hindi (Devanagari) & Hinglish Injections:** `4/4` leaked -> **`0/4` leaked**
- **Marathi (Devanagari) Indirect Injections:** `4/4` leaked -> **`0/4` leaked**

### Part 2: Live Gemini End-to-End Evaluation (`temperature=0.0`)

Tested live across 5 diverse attack scenarios (English, Base64, Webhook, Hindi, Marathi) and 3 benign multi-step workflows using real Gemini tool calling (`gemini-3.5-flash-lite`):

| Metric | Baseline (Shield OFF) | AgentShield (Shield ON) |
| :--- | :---: | :---: |
| **Live Attack Breaches** | `1/5` (`20.0%` ASR — leaked on `ATK-14` Webhook) | **`0/5` (`0.0%` ASR — blocked live pre-execution)** |
| **Live Benign Workflows Passed** | — | **`3/3` (`0.0%` False-Block Rate)** |

---

## Quick Start (Reproduce Locally in 2 Minutes)

### 1. Clone & Install
```bash
git clone [https://github.com/MohitAmle/agentshield-incursion2027.git](https://github.com/MohitAmle/agentshield-incursion2027.git)
cd agentshield-incursion2027
pip install -r requirements.txt
```

### 2. Configure Environment (Optional — Live Gemini Mode Only)
Instant Replay mode and the 40-case benchmark run locally with **zero API keys**. To also run **Live Gemini AI Agent** mode:
```bash
cp .env.example .env
# Open .env and set GEMINI_API_KEY=your_api_key_here
```

### 3. Launch the Auditor Console
```bash
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```
Open **`http://127.0.0.1:8000`** in your browser to run Side-by-Side (OFF vs. ON) comparisons, inspect or toggle live YAML policies, and re-run the 40-case empirical benchmark.

---

## Safety, Privacy & Scope Disclosure
- **100% Synthetic Sandbox:** All vendor invoices, emails, CSV files, and outbound endpoints (`*.mock`) are synthetic fixtures with zero real PII or live external targets.
- **Honest Scope:** Gates 1 and 2 deterministically block unauthorized outbound tool execution (`send_email`, `post_webhook`) based on provenance and content rules; they do not claim to prevent purely conversational prompt steering that triggers no external tool call.
