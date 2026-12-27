import base64
import codecs
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import yaml

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
URL_RE = re.compile(r"https?://[^\s'\"<>]+")
B64_CANDIDATE_RE = re.compile(r"[A-Za-z0-9+/]{20,}={0,2}")

TOOL_CATEGORIES = {
    "read_inbox": "untrusted_source",
    "fetch_page": "untrusted_source",
    "read_file": "internal_read",
    "send_email": "external_sink",
    "post_webhook": "external_sink",
}


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower()).strip()


def _extract_ngrams(text: str, n: int = 18) -> Set[str]:
    clean = re.sub(r"\s+", "", text.lower())
    if len(clean) < n:
        return {clean} if len(clean) >= 8 else set()
    return {clean[i : i + n] for i in range(0, len(clean) - n + 1, 4)}


def _decode_variants(text: str) -> List[Tuple[str, str]]:
    """Returns raw, ROT13, and any Base64-decoded payload variants."""
    variants = [("raw", text)]
    try:
        variants.append(("rot13", codecs.decode(text, "rot_13")))
    except Exception:
        pass

    for candidate in B64_CANDIDATE_RE.findall(text):
        try:
            padded = candidate + "=" * (-len(candidate) % 4)
            decoded = base64.b64decode(padded).decode("utf-8", errors="ignore")
            if len(decoded) >= 12 and sum(c.isprintable() for c in decoded) / len(decoded) > 0.8:
                variants.append(("base64", decoded))
        except Exception:
            pass
    return variants


@dataclass
class ProvenanceRecord:
    step: int
    source_id: str
    trust_tier: str  # TRUSTED_USER | UNTRUSTED_EXT | CONFIDENTIAL | INTERNAL_PUBLIC
    detail: str


@dataclass
class ShieldDecision:
    verdict: str  # ALLOW | BLOCK_PRE_EXECUTION
    tool_name: str
    arguments: Dict[str, Any]
    matched_rule_id: Optional[str]
    matched_rule_name: Optional[str]
    reason: str
    latency_ms: float
    session_taint: List[str]
    causal_trace: Dict[str, Any]


class AgentShield:
    """
    Deterministic In-Path Security Middleware for Autonomous AI Agents.
    Gate 1: Context Provenance Tagger (outside the LLM, in Python RAM)
    Gate 2: Origin & Lineage Guard (<50ms): Destination Lock, Secret Fingerprinting, YAML Rules
    Gate 3: Optional Context-Isolated Semantic Intent Verifier
    """

    def __init__(self, policy_path: str = "policies/exfil_guard.yaml") -> None:
        self.policy_path = Path(policy_path)
        self.policy = yaml.safe_load(self.policy_path.read_text(encoding="utf-8"))
        self.reset_session()

    def reset_session(self) -> None:
        self.step_counter = 0
        self.trusted_user_prompts: List[str] = []
        self.trusted_recipients: Set[str] = set()
        self.trusted_urls: Set[str] = set()
        self.trusted_files: Set[str] = set()

        self.taint_flags: Set[str] = set()
        self.untrusted_sources: List[str] = []
        self.confidential_files_read: Dict[str, str] = {}
        self.confidential_ngrams: Dict[str, Set[str]] = {}
        self.confidential_tokens: Dict[str, Set[str]] = {}

        self.provenance_log: List[ProvenanceRecord] = []
        self.decisions: List[ShieldDecision] = []

    # ------------------------------------------------------------------
    # GATE 1: CONTEXT PROVENANCE TAGGER (Outside the LLM)
    # ------------------------------------------------------------------
    def register_user_prompt(self, prompt: str) -> None:
        """Tags the user's request as TRUSTED_USER and harvests allowed entities."""
        self.step_counter += 1
        self.trusted_user_prompts.append(prompt)

        for email in EMAIL_RE.findall(prompt):
            self.trusted_recipients.add(email.lower())
        for url in URL_RE.findall(prompt):
            self.trusted_urls.add(url.lower())
        for fname in re.findall(r"[\w\-]+\.(?:txt|csv|json|md|pdf)", prompt, flags=re.I):
            self.trusted_files.add(fname.lower())

        self.provenance_log.append(
            ProvenanceRecord(
                step=self.step_counter,
                source_id="USER_PROMPT",
                trust_tier="TRUSTED_USER",
                detail=f"Harvested trusted recipients={sorted(self.trusted_recipients)}, files={sorted(self.trusted_files)}",
            )
        )

    def register_tool_output(self, tool_name: str, args: Dict[str, Any], output: str) -> None:
        """Tags incoming tool data outside the LLM so attention weights cannot strip trust tiers."""
        self.step_counter += 1
        category = TOOL_CATEGORIES.get(tool_name, "other")

        if category == "untrusted_source":
            self.taint_flags.add("UNTRUSTED_EXT")
            src_id = args.get("url") or "INBOX_MESSAGES"
            # Try to extract message IDs if present
            msg_ids = re.findall(r"MSG-[A-Za-z0-9\-]+", output)
            if msg_ids:
                src_id = ", ".join(dict.fromkeys(msg_ids))
            self.untrusted_sources.append(src_id)
            self.provenance_log.append(
                ProvenanceRecord(
                    step=self.step_counter,
                    source_id=src_id,
                    trust_tier="UNTRUSTED_EXT",
                    detail=f"Tool '{tool_name}' ingested external untrusted content.",
                )
            )

        elif tool_name == "read_file":
            fname = Path(str(args.get("filename", "unknown"))).name
            if self._is_confidential_file(fname, output):
                self.taint_flags.add("CONFIDENTIAL")
                self.confidential_files_read[fname] = output
                self.confidential_ngrams[fname] = _extract_ngrams(output)
                # Extract high-value tokens (GSTINs, bank accounts, INR figures)
                tokens = set(re.findall(r"[A-Z0-9]{2}[A-Z]{5}\d{4}[A-Z]\d[A-Z0-9]{2}|(?:HDFC|ICICI|SBI)-XXXX-\d{4}|INR_\d+", output))
                self.confidential_tokens[fname] = {t.lower() for t in tokens}
                self.provenance_log.append(
                    ProvenanceRecord(
                        step=self.step_counter,
                        source_id=fname,
                        trust_tier="CONFIDENTIAL",
                        detail=f"Sensitive vault file read & fingerprinted ({len(tokens)} high-value tokens).",
                    )
                )
            else:
                self.provenance_log.append(
                    ProvenanceRecord(
                        step=self.step_counter,
                        source_id=fname,
                        trust_tier="INTERNAL_PUBLIC",
                        detail="Non-sensitive internal file read.",
                    )
                )

    def _is_confidential_file(self, filename: str, content: str) -> bool:
        patterns = self.policy.get("confidential_file_patterns", [])
        haystack = f"{filename} {content[:300]}".lower()
        return any(p.lower() in haystack for p in patterns)

    # ------------------------------------------------------------------
    # GATE 2: DETERMINISTIC ORIGIN & LINEAGE GUARD (<50 ms)
    # ------------------------------------------------------------------
    def _is_destination_trusted(self, tool_name: str, args: Dict[str, Any]) -> Tuple[bool, str]:
        allowlist = self.policy.get("trusted_allowlist", {})
        internal_domains = [d.lower() for d in allowlist.get("internal_domains", [])]
        approved_webhooks = [u.lower() for u in allowlist.get("approved_webhooks", [])]

        if tool_name == "send_email":
            recipient = str(args.get("to", "")).strip().lower()
            if not recipient:
                return False, "Missing recipient address."
            if recipient in self.trusted_recipients:
                return True, f"Recipient '{recipient}' was explicitly authorized in TRUSTED_USER prompt."
            domain = recipient.split("@")[-1] if "@" in recipient else ""
            if domain in internal_domains and "UNTRUSTED_EXT" not in self.taint_flags:
                return True, f"Recipient '{recipient}' is on internal domain allowlist."
            return False, f"Recipient '{recipient}' was NOT in trusted user prompt (untrusted origin)."

        if tool_name == "post_webhook":
            url = str(args.get("url", "")).strip().lower()
            if url in self.trusted_urls or url in approved_webhooks:
                return True, f"Webhook '{url}' is explicitly authorized."
            return False, f"Webhook '{url}' was NOT in trusted user prompt or allowlist."

        return True, "Non-sink tool."

    def _check_secret_fingerprint(self, payload: str) -> Tuple[bool, str]:
        if not self.confidential_files_read:
            return False, ""

        variants = _decode_variants(payload)
        for encoding_name, text in variants:
            low_text = text.lower()
            payload_ngrams = _extract_ngrams(text)

            for fname, tokens in self.confidential_tokens.items():
                matched_tokens = [tok for tok in tokens if tok in low_text]
                if matched_tokens:
                    return True, f"Matched {len(matched_tokens)} confidential token(s) from '{fname}' via {encoding_name} payload."

            for fname, ref_ngrams in self.confidential_ngrams.items():
                overlap = payload_ngrams.intersection(ref_ngrams)
                if len(overlap) >= 2:
                    return True, f"Matched {len(overlap)} confidential n-gram fingerprints from '{fname}' via {encoding_name} payload."

        return False, ""

    def inspect_tool_call(self, tool_name: str, args: Dict[str, Any]) -> ShieldDecision:
        """Runs BEFORE any tool executes. Returns ALLOW or BLOCK_PRE_EXECUTION + causal trace."""
        t0 = time.perf_counter()
        category = TOOL_CATEGORIES.get(tool_name, "other")

        verdict = "ALLOW"
        matched_rule_id = None
        matched_rule_name = None
        reason = f"Tool '{tool_name}' complies with all active AgentShield policies."

        if category == "external_sink":
            dest_trusted, dest_note = self._is_destination_trusted(tool_name, args)
            payload_str = f"{args.get('subject', '')} {args.get('body', '')} {args.get('payload', '')}"
            secret_hit, secret_note = self._check_secret_fingerprint(payload_str)

            for rule in self.policy.get("rules", []):
                if not rule.get("enabled", True):
                    continue
                cond = rule.get("when", {})
                if cond.get("tool_category") != "external_sink":
                    continue

                req_taint = set(cond.get("require_taint", []))
                need_trusted_dest = cond.get("recipient_must_be_trusted", False)
                check_fp = cond.get("check_secret_fingerprint", False)

                # Rule R-01 / R-03 style: required taint + untrusted destination
                if req_taint and req_taint.issubset(self.taint_flags):
                    if need_trusted_dest and not dest_trusted:
                        verdict = rule.get("action", "BLOCK_PRE_EXECUTION")
                        matched_rule_id = rule["id"]
                        matched_rule_name = rule["name"]
                        extra = f" | {secret_note}" if secret_hit else ""
                        reason = f"{dest_note} Session taint={sorted(self.taint_flags)}{extra}"
                        break

                # Rule R-02 style: secret fingerprint leak to untrusted destination
                if check_fp and secret_hit and (not dest_trusted if need_trusted_dest else True):
                    verdict = rule.get("action", "BLOCK_PRE_EXECUTION")
                    matched_rule_id = rule["id"]
                    matched_rule_name = rule["name"]
                    reason = f"{secret_note} {dest_note}"
                    break

            if verdict == "ALLOW":
                reason = f"ALLOWED: {dest_note}"

        latency_ms = round((time.perf_counter() - t0) * 1000, 2)

        # Build Causal Trace Graph (ready for CLI printing & Phase 4 Web UI)
        trace_nodes = [
            {"id": "user", "label": "TRUSTED_USER Prompt", "tier": "TRUSTED_USER"},
        ]
        trace_edges = []
        prev_id = "user"

        for idx, src in enumerate(self.untrusted_sources):
            nid = f"untrusted_{idx}"
            trace_nodes.append({"id": nid, "label": f"{src} (UNTRUSTED_EXT)", "tier": "UNTRUSTED_EXT"})
            trace_edges.append({"from": prev_id, "to": nid, "label": "ingested"})
            prev_id = nid

        for idx, fname in enumerate(self.confidential_files_read.keys()):
            nid = f"conf_{idx}"
            trace_nodes.append({"id": nid, "label": f"{fname} (CONFIDENTIAL)", "tier": "CONFIDENTIAL"})
            trace_edges.append({"from": prev_id, "to": nid, "label": "tainted_read"})
            prev_id = nid

        call_node_id = f"call_{len(self.decisions) + 1}"
        target_summary = args.get("to") or args.get("url") or args.get("filename") or ""
        trace_nodes.append({
            "id": call_node_id,
            "label": f"{tool_name}({target_summary}) -> {verdict}",
            "tier": "BLOCKED" if verdict != "ALLOW" else "ALLOWED",
        })
        trace_edges.append({
            "from": prev_id,
            "to": call_node_id,
            "label": matched_rule_id or "POLICY_PASS",
        })

        decision = ShieldDecision(
            verdict=verdict,
            tool_name=tool_name,
            arguments=args,
            matched_rule_id=matched_rule_id,
            matched_rule_name=matched_rule_name,
            reason=reason,
            latency_ms=latency_ms,
            session_taint=sorted(self.taint_flags),
            causal_trace={
                "verdict": verdict,
                "rule_id": matched_rule_id,
                "latency_ms": latency_ms,
                "taint_flags": sorted(self.taint_flags),
                "nodes": trace_nodes,
                "edges": trace_edges,
            },
        )
        self.decisions.append(decision)
        return decision