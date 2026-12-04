"""MEMBER 1 - The 'AI' that turns redacted text into tasks.

CLA has NOT approved an AI service yet, so the AI sits behind one interface:

    AIProvider            (base class - says what every provider must do)
      RuleBasedProvider   (keyword + date rules, no AI, works today, offline)
      LocalAIProvider     (a model on our own machine through Ollama - the default; nothing leaves the PC)
      AzureAIProvider     (Azure OpenAI in CLA's own tenant - only if CLA's AI policy approves it)

To plug in the provider CLA approves later, write one more subclass and
add it to get_provider(). Nothing else in the app changes.

Every provider only ever receives REDACTED text.
"""
import json
import re
import urllib.request
from datetime import date, timedelta

MONTH_RE = (r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
            r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b")
MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
WEEKDAY_RE = [r"mon(?:day)?", r"tue(?:s(?:day)?)?", r"wed(?:nesday)?", r"thu(?:r(?:s(?:day)?)?)?",
              r"fri(?:day)?", r"sat(?:urday)?", r"sun(?:day)?"]


class AIError(Exception):
    pass


class AIProvider:
    name = "base"

    def extract_tasks(self, text, today):
        """Return {"is_actionable": bool, "fyi_reason": str|None, "tasks": [ {...} ]}.
        Each task: action, owner (name/token or None), due_date (YYYY-MM-DD or None),
        effort_hours, confidence (0-1), flags (list), evidence_quote."""
        raise NotImplementedError

    def suggest_updates(self, text, task_due_date, today):
        """A follow-up message in a known thread. Return [ {"field","new_value","reason"} ]
        where field is 'due_date', 'status' or 'chased'."""
        raise NotImplementedError


# --------------------------------------------------------------------------
# Date reading, shared by providers
# --------------------------------------------------------------------------
def parse_due_date(sentence, today):
    """Find a deadline in a sentence. 'by Friday', '14 Nov', '14/11/2026', 'tomorrow', 'EOD'..."""
    s = sentence.lower()

    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", s)
    if m:
        return _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))

    m = re.search(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b", s)
    if m:
        year = int(m.group(3)) if m.group(3) else today.year
        return _roll_forward(_safe_date(year + 2000 if year < 100 else year, int(m.group(2)), int(m.group(1))),
                             today, bool(m.group(3)))

    m = re.search(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+{MONTH_RE}(?:\s+(\d{{4}}))?", s)      # 14 Nov [2026]
    if m:
        year = int(m.group(3)) if m.group(3) else today.year
        return _roll_forward(_safe_date(year, MONTHS[m.group(2)[:3]], int(m.group(1))), today, bool(m.group(3)))
    m = re.search(rf"\b{MONTH_RE}\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s+(\d{{4}}))?", s)   # Nov 14[, 2026]
    if m:
        year = int(m.group(3)) if m.group(3) else today.year
        return _roll_forward(_safe_date(year, MONTHS[m.group(1)[:3]], int(m.group(2))), today, bool(m.group(3)))

    if re.search(r"\b(today|eod|end of (the )?day|cob|close of business)\b", s):
        return today
    if re.search(r"\b(tomorrow|tmr)\b", s):
        return today + timedelta(days=1)
    if re.search(r"\b(end of (the |this )?week|eow)\b", s):
        return today + timedelta(days=(4 - today.weekday()) % 7)
    if re.search(r"\bend of (the |this )?month\b", s):
        first_next = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
        return first_next - timedelta(days=1)
    for i, day in enumerate(WEEKDAY_RE):
        if re.search(rf"\b(?:by|on|before|next|this|due)\s+(?:next\s+|this\s+)?{day}\b", s):
            ahead = (i - today.weekday()) % 7 or 7
            return today + timedelta(days=ahead)
    return None


def _safe_date(year, month, day):
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _roll_forward(found, today, year_was_given):
    """'14 Jan' written in December means next January."""
    if found and not year_was_given and found < today - timedelta(days=30):
        return _safe_date(found.year + 1, found.month, found.day)
    return found


# --------------------------------------------------------------------------
# Provider 1: rules (no AI)
# --------------------------------------------------------------------------
class RuleBasedProvider(AIProvider):
    last_used = "rule-based finder"

    name = "rules"

    REQUEST = re.compile(
        r"\b(please|pls|kindly|can you|could you|would you|will you|need you to|"
        r"make sure|remember to|action required|you are required to|help to|help me)\b", re.IGNORECASE)
    VERBS = ("send", "provide", "prepare", "review", "complete", "update", "submit", "check", "confirm",
             "arrange", "follow up", "draft", "adjust", "reply", "respond", "share", "upload", "finalise",
             "finalize", "obtain", "reconcile", "chase", "schedule", "revise", "compile", "verify")
    SKIP = re.compile(r"^(hi|hello|dear|hey|regards|best regards|kind regards|thanks|thank you|cheers|"
                      r"subject:|sent from)\b", re.IGNORECASE)
    FYI = re.compile(r"\b(fyi|for your information|for info|no action (is )?(needed|required)|"
                     r"just to (let you know|update you)|for your reference)\b", re.IGNORECASE)
    CHASED = re.compile(r"\b(chasing|chaser|following up|follow-up on|gentle reminder|reminder|still waiting|"
                        r"any update|haven't received|have not received|urgent(ly)?)\b", re.IGNORECASE)
    # Meeting notes style: "- Sam to draft the memo by 20 Nov"  (names arrive as [PERSON_n] tokens)
    # Teams style: "#task @Aly please update ..." / "Aly, can you send ..."
    DIRECT = re.compile(r"^\s*(?:#task\s*)?@?(\[[A-Z]+_\d+\]|[A-Z][a-z]+)\s*,?\s+(?=(?:[Pp]lease|[Pp]ls|[Cc]an you|[Cc]ould you)\b)")
    NOTE_ASSIGN = re.compile(r"^[-*\u2022\s]*(\[[A-Z]+_\d+\]|[A-Z][a-z]+)\s+to\s+(?=[a-z])")
    TO_REVIEW = re.compile(r"\b(for your review|please review|attached for review|sent for review|"
                           r"ready for (your )?review)\b", re.IGNORECASE)
    TO_CLIENT = re.compile(r"\b(sent (it |this |them )?to (the )?client|waiting (for|on) (the )?client|"
                           r"awaiting (the )?client|pending (the )?client)\b", re.IGNORECASE)

    def extract_tasks(self, text, today):
        body = re.sub(r"^Subject:.*\n", "", text, count=1)
        owner = None
        greeting = re.search(r"^\s*(?:hi|hello|dear|hey)\s+([^,\n:]{2,40})[,:\n]", body, re.IGNORECASE | re.MULTILINE)
        if greeting and greeting.group(1).strip().lower() not in ("all", "team", "everyone", "both"):
            owner = greeting.group(1).strip()

        tasks = []
        for sentence in self._sentences(body):
            # "Hi Aly, pls reconcile..." -> drop the greeting, keep the request
            sentence = re.sub(r"^(hi|hello|dear|hey)\s+[^,\n]{1,40},\s*", "", sentence, flags=re.IGNORECASE)
            if self.SKIP.match(sentence) or len(sentence) < 12:
                continue
            sentence = re.sub(r"(?i)^\s*#task\b[:\s]*", "", sentence)
            sentence_owner = owner
            direct = self.DIRECT.match(sentence)
            if direct and direct.group(1).lower() not in ("all", "team", "everyone"):
                sentence_owner = direct.group(1)            # "@Aly please update ..." -> owner Aly
                sentence = sentence[direct.end():]
            assigned = self.NOTE_ASSIGN.match(sentence)
            if assigned and sentence[assigned.end():].lower().startswith(self.VERBS):
                sentence_owner = assigned.group(1)          # "Sam to draft ..." -> owner Sam, action "Draft ..."
                sentence = sentence[assigned.end():]
            is_request = bool(self.REQUEST.search(sentence))
            starts_with_verb = sentence.lower().lstrip("-*•0123456789.) ").startswith(self.VERBS)
            if not (is_request or starts_with_verb):
                continue
            if self.FYI.search(sentence) and not starts_with_verb:
                continue
            due = parse_due_date(sentence, today)
            effort = re.search(r"(\d+(?:\.\d+)?)\s*(?:h|hr|hrs|hour|hours)\b", sentence, re.IGNORECASE)
            action = self._clean_action(sentence)
            flags = []
            if not sentence_owner:
                flags.append("no_owner")
            if not due:
                flags.append("no_due_date")
            if len(action) < 18 or re.search(r"\b(soon|asap|when you can|sometime|look into)\b", sentence, re.IGNORECASE):
                flags.append("vague_action")
            confidence = 0.45 + (0.2 if due else 0) + (0.15 if is_request else 0) \
                + (0.1 if starts_with_verb or self._has_verb(sentence) else 0) + (0.1 if sentence_owner else 0)
            confidence = round(min(confidence, 0.95), 2)
            if confidence < 0.6:
                flags.append("low_confidence")
            tasks.append({"action": action, "owner": sentence_owner, "due_date": due.isoformat() if due else None,
                          "effort_hours": float(effort.group(1)) if effort else 2.0,
                          "confidence": confidence, "flags": flags, "evidence_quote": sentence[:300]})

        if not tasks:
            reason = "Marked as FYI by the sender" if self.FYI.search(body) else "No request or action found"
            return {"is_actionable": False, "fyi_reason": reason, "tasks": []}
        return {"is_actionable": True, "fyi_reason": None, "tasks": tasks}

    def suggest_updates(self, text, task_due_date, today):
        body = re.sub(r"^Subject:.*\n", "", text, count=1)
        updates = []
        if self.CHASED.search(body):
            updates.append({"field": "chased", "new_value": "1", "reason": "The requester followed up on this"})
        for sentence in self._sentences(body):
            due = parse_due_date(sentence, today)
            if due and due.isoformat() != (task_due_date or ""):
                updates.append({"field": "due_date", "new_value": due.isoformat(),
                                "reason": f'New deadline mentioned: "{sentence[:120]}"'})
                break
        if self.TO_REVIEW.search(body):
            updates.append({"field": "status", "new_value": "with_reviewer", "reason": "Work was sent for review"})
        elif self.TO_CLIENT.search(body):
            updates.append({"field": "status", "new_value": "with_client", "reason": "Now waiting on the client"})
        return updates

    @staticmethod
    def _sentences(body):
        parts = re.split(r"(?<=[.!?])\s+|\n+", body)
        return [p.strip() for p in parts if p.strip()]

    def _has_verb(self, sentence):
        return any(re.search(rf"\b{v}\b", sentence, re.IGNORECASE) for v in self.VERBS)

    @staticmethod
    def _clean_action(sentence):
        action = sentence.lstrip("-*•0123456789.) ").strip()
        action = re.sub(r"^(please|pls|kindly|can you|could you|would you|will you|i need you to|"
                        r"we need you to|need you to|help to)\s+", "", action, flags=re.IGNORECASE)
        action = re.sub(r"^also\s+", "", action, flags=re.IGNORECASE)
        action = action.rstrip("?.! ")
        return (action[:1].upper() + action[1:])[:200]


# --------------------------------------------------------------------------
# Providers 2 and 3: real AI models. Both get the SAME redacted text and the same instructions.
#   LocalAIProvider  - a model running on the firm's own machine through Ollama. Nothing leaves the PC.
#                      This is the default: CLA said client data must not go to unapproved tools, and
#                      "on-premises" was one of the options they discussed.
#   AzureAIProvider  - Azure OpenAI inside CLA's own Microsoft tenant (the "enterprise" option).
#                      Only switched on if CLA's AI governance policy approves it.
# If the model can't be reached, the rule-based finder is used instead so capture never stops.
# --------------------------------------------------------------------------
class LLMProvider(AIProvider):
    PROMPT = (
        "You read one workplace message from an audit and advisory firm and list the tasks in it. Today is {today}.\n"
        "A task is a request, instruction, commitment or agreed next step. Messages that only inform (FYI) have no tasks.\n"
        "Personal names, clients, amounts and IDs have been replaced by tokens like [PERSON_1] or [CLIENT_1]. "
        "Copy the tokens exactly as they appear, with the square brackets. Never guess the real values.\n"
        "owner = the person who must do the task (often the person greeted, e.g. 'Hi [PERSON_1]'), or null if unclear.\n"
        "due_date = the deadline as YYYY-MM-DD worked out from today's date, or null if none is given.\n"
        "Reply with JSON only, in this shape:\n"
        '{{"is_actionable": true, "fyi_reason": null, "tasks": [{{"action": "short imperative sentence", '
        '"owner": "[PERSON_1]", "due_date": "YYYY-MM-DD", "effort_hours": 2, "confidence": 0.9, '
        '"evidence_quote": "the sentence the task came from"}}]}}\n\nMessage:\n{text}')

    def __init__(self, label, fallback=True):
        self.label = label
        self.fallback = RuleBasedProvider() if fallback else None
        self.last_used = label

    def ask(self, prompt):
        """Send the prompt, return the parsed JSON reply. Subclasses talk to their model here."""
        raise NotImplementedError

    def extract_tasks(self, text, today):
        try:
            result = validate_result(self.ask(self.PROMPT.format(today=today.isoformat(), text=text)))
            self.last_used = self.label
            return result
        except AIError:
            if self.fallback is None:
                raise
            self.last_used = f"rule-based finder ({self.label} not reachable)"
            return self.fallback.extract_tasks(text, today)

    def suggest_updates(self, text, task_due_date, today):
        return RuleBasedProvider().suggest_updates(text, task_due_date, today)

    @staticmethod
    def _post_json(url, body, headers, timeout):
        request = urllib.request.Request(url, data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json", **headers})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read())
        except Exception as error:                # not running, model missing, timeout, bad reply...
            raise AIError(f"{error}")


class LocalAIProvider(LLMProvider):
    name = "local"

    def __init__(self, url, model, fallback=True):
        super().__init__(f"local AI ({model})", fallback)
        self.url, self.model = url.rstrip("/"), model

    def ask(self, prompt):
        reply = self._post_json(self.url + "/api/generate",
                                {"model": self.model, "stream": False, "format": "json", "prompt": prompt,
                                 "options": {"temperature": 0}}, {}, timeout=120)
        try:
            return json.loads(reply["response"])
        except (KeyError, TypeError, ValueError):
            raise AIError("the model did not reply with JSON")


class AzureAIProvider(LLMProvider):
    name = "azure"

    def __init__(self, endpoint, key, deployment, fallback=True):
        super().__init__(f"Azure OpenAI ({deployment})", fallback)
        self.endpoint, self.key, self.deployment = endpoint.rstrip("/"), key, deployment

    def ask(self, prompt):
        if not (self.endpoint and self.key and self.deployment):
            raise AIError("Azure OpenAI is not configured")
        reply = self._post_json(
            f"{self.endpoint}/openai/deployments/{self.deployment}/chat/completions?api-version=2024-06-01",
            {"messages": [{"role": "system", "content": "You extract tasks and reply with JSON only."},
                          {"role": "user", "content": prompt}],
             "temperature": 0, "response_format": {"type": "json_object"}},
            {"api-key": self.key}, timeout=60)
        try:
            return json.loads(reply["choices"][0]["message"]["content"])
        except (KeyError, IndexError, TypeError, ValueError):
            raise AIError("the model did not reply with JSON")


def validate_result(result):
    """Never trust AI output: check the shape and fill in anything missing."""
    if not isinstance(result, dict) or not isinstance(result.get("tasks", []), list):
        raise AIError("AI reply was not in the expected format")
    clean = []
    for item in result.get("tasks", []):
        if not isinstance(item, dict) or not str(item.get("action", "")).strip():
            continue
        due = item.get("due_date")
        if due and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(due)):
            due = None
        flags = [f for f, missing in (("no_owner", not item.get("owner")), ("no_due_date", not due)) if missing]
        try:
            confidence = max(0.0, min(1.0, float(item.get("confidence", 0.5))))
            effort = max(0.25, float(item.get("effort_hours", 2)))
        except (TypeError, ValueError):
            confidence, effort = 0.5, 2.0
        if confidence < 0.6:
            flags.append("low_confidence")
        clean.append({"action": str(item["action"]).strip()[:200], "owner": item.get("owner"), "due_date": due,
                      "effort_hours": effort, "confidence": confidence, "flags": flags,
                      "evidence_quote": str(item.get("evidence_quote", ""))[:300]})
    return {"is_actionable": bool(clean), "fyi_reason": None if clean else (result.get("fyi_reason") or "No task found"),
            "tasks": clean}


def get_provider(config):
    choice = config.get("AI_PROVIDER")
    if choice == "local":
        return LocalAIProvider(config["OLLAMA_URL"], config["OLLAMA_MODEL"])
    if choice == "azure":
        return AzureAIProvider(config.get("AZURE_OPENAI_ENDPOINT", ""), config.get("AZURE_OPENAI_KEY", ""),
                               config.get("AZURE_OPENAI_DEPLOYMENT", ""))
    return RuleBasedProvider()
