import math
import re
from collections import defaultdict

STOPWORDS = frozenset({
    "a", "an", "the", "to", "in", "for", "of", "on", "is", "at", "by",
    "with", "and", "or", "but", "not", "this", "that", "it", "its",
    "be", "are", "was", "were", "been", "can", "will", "would", "could",
    "should", "may", "might", "do", "does", "did", "has", "have", "had",
    "no", "yes", "so", "if", "as", "from", "about", "into", "through",
    "during", "before", "after", "above", "below", "up", "down", "out",
    "off", "over", "under", "again", "further", "then", "once", "here",
    "there", "when", "where", "why", "how", "all", "each", "every",
    "both", "few", "more", "most", "other", "some", "such", "only",
    "own", "same", "new", "now", "just", "also", "very", "too",
    "please", "go",
    # Question/object pronouns: pure noise in queries ("play ME the song",
    # "list MY todos", "WHAT is trending") that spuriously matched tool
    # descriptions ("my favorites", "what's trending"). Seen live: "list my
    # todos" selected document+music on top of todo.
    "me", "my", "what",
})

_ALIASES = {
    "repo": "repository",
    "repos": "repository",
    "repositories": "repository",
    "staging": "staged",
    "changed": "change",
    "changes": "change",
    "coming": "come",
    "commits": "commit",
    "committed": "commit",
    "committing": "commit",
    "branches": "branch",
    "releases": "release",
    "tags": "tag",
    "files": "file",
    "diffs": "diff",
    "urls": "url",
    "pages": "page",
    "elements": "element",
    "logs": "log",
    "statuses": "status",
}


# Disambiguation disclaimers ("Do NOT use X...", "NEVER ...", "ONLY ...")
# are written for the LLM, not for retrieval: they name OTHER tools' terms
# ("songs", "web search", "projects") which would pollute this group's index
# and make unrelated groups match (seen live: adding "for songs use
# music_play" to search descriptions made the data group match song queries).
# The index uses only the capability sentence; the LLM still sees the full text.
_INDEX_STRIP_RE = None  # compiled lazily to keep import cost zero


def _index_text(desc: str) -> str:
    global _INDEX_STRIP_RE
    if _INDEX_STRIP_RE is None:
        import re as _re
        _INDEX_STRIP_RE = _re.compile(
            r"\s(Do NOT use|NEVER|ONLY|Only use|Use instead)\b", _re.IGNORECASE)
    parts = _INDEX_STRIP_RE.split(desc or "", maxsplit=1)
    return parts[0].rstrip() if len(parts) > 1 else parts[0]


def _stem(word: str) -> str:
    if len(word) <= 3:
        return word
    w = word
    if w.endswith("ing") and len(w) > 4:
        base = w[:-3]
        if len(base) >= 2 and base[-1] == base[-2]:
            base = base[:-1]
        if len(base) >= 2:
            return base
    if w.endswith("ed") and len(w) > 4:
        base = w[:-2]
        if len(base) >= 2 and base[-1] == base[-2]:
            base = base[:-1]
        if len(base) >= 2:
            return base
    if w.endswith("ly") and len(w) > 4:
        return w[:-2]
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith("s") and not w.endswith("ss") and len(w) > 3:
        return w[:-1]
    return w


class ToolSelector:
    """Inverted group index for selecting which tool groups to activate.

    Replaces hand-written keyword regexes with a TF-IDF weighted inverted
    index built automatically from tool descriptions. Latency: <<0.01ms.

    Usage:
        selector = ToolSelector()
        selector.build_index(all_tools, group_sets)
        active_names = selector.select_tool_names("show the git log")
        # → {"create_todo", ..., "git_status", "git_log", ...}
    """

    def __init__(self, threshold: float = 0.9):
        self._index: dict[str, dict[str, float]] = {}
        self._group_sets: dict[str, set[str]] = {}
        self._threshold = threshold

    def build_index(
        self,
        tools: list[dict],
        group_sets: dict[str, set[str]],
    ):
        """Build TF-IDF weighted inverted index from tool descriptions.

        Args:
            tools: Full list of tool dicts (local + MCP merged).
            group_sets: Mapping of group name → set of tool names in that group.
        """
        self._group_sets = {k: set(v) for k, v in group_sets.items()}
        self._index = {}

        tool_by_name: dict[str, dict] = {}
        for t in tools:
            if "function" in t and "name" in t["function"]:
                tool_by_name[t["function"]["name"]] = t
            elif "name" in t:
                tool_by_name[t["name"]] = t

        group_corpus: dict[str, list[str]] = {g: [] for g in self._group_sets}
        for group_name, tool_names in self._group_sets.items():
            for tool_name in tool_names:
                tool = tool_by_name.get(tool_name)
                if tool is None:
                    continue
                desc = tool["function"].get("description", "") or ""
                text = f"{tool_name} {_index_text(desc)}"
                group_corpus[group_name].append(text)

        group_term_counts: dict[str, dict[str, int]] = {}

        for group_name, texts in group_corpus.items():
            term_counts: dict[str, int] = defaultdict(int)
            for text in texts:
                for token in self._tokenize(text):
                    term_counts[token] += 1
            group_term_counts[group_name] = dict(term_counts)

        n_groups = len(self._group_sets)
        all_terms: set[str] = set()
        for counts in group_term_counts.values():
            all_terms.update(counts.keys())

        term_group_freq: dict[str, int] = defaultdict(int)
        for term in all_terms:
            for group_name in self._group_sets:
                if group_term_counts.get(group_name, {}).get(term, 0) > 0:
                    term_group_freq[term] += 1

        k1 = 1.2
        for term in all_terms:
            groups_containing = term_group_freq[term]
            idf = math.log(n_groups / (1 + groups_containing)) + 1
            penalty = 1.0 / (groups_containing ** 0.5)
            group_scores: dict[str, float] = {}
            for group_name in self._group_sets:
                count = group_term_counts.get(group_name, {}).get(term, 0)
                if count > 0:
                    tf = count / (count + k1)
                    score = tf * idf * penalty
                    group_scores[group_name] = score
            if group_scores:
                self._index[term] = group_scores

    def select(self, query: str) -> set[str]:
        tokens = self._tokenize(query)
        scores: dict[str, float] = defaultdict(float)

        for token in tokens:
            if token in self._index:
                for group_name, score in self._index[token].items():
                    scores[group_name] += score

        # No always-on group: ToolRouter supplies ESSENTIALS explicitly.
        # (Previously {"core"} forced ~100+ tools on every query.)
        # The legacy 'core' monolith (~110 tools incl. music/search/project)
        # is NEVER returned: it matches almost any query and would defeat
        # routing by dumping the full set into selector hits (seen live:
        # "play me the radhima song" selected core -> 118 routed -> cap 100).
        return {g for g, _ in self.select_ranked(query, _scores=scores)}

    def select_ranked(self, query: str, _scores: dict | None = None) -> list[tuple[str, float]]:
        """Active groups (score >= threshold, never 'core'), best first."""
        if _scores is None:
            _scores = defaultdict(float)
            for token in self._tokenize(query):
                for group_name, score in self._index.get(token, {}).items():
                    _scores[group_name] += score
        ranked = [(g, s) for g, s in _scores.items()
                  if g != "core" and s >= self._threshold]
        ranked.sort(key=lambda x: (-x[1], x[0]))
        return ranked

    def select_tool_names(self, query: str, max_groups: int | None = None) -> set[str]:
        """Tool names of the selected groups. ``max_groups`` keeps only the
        best-scoring groups (used for `general` turns so a vague message cannot
        pull in several large groups)."""
        ranked = self.select_ranked(query)
        if max_groups:
            ranked = ranked[:max_groups]
        active_groups = {g for g, _ in ranked}
        names: set[str] = set()
        for group_name in active_groups:
            if group_name in self._group_sets:
                names.update(self._group_sets[group_name])
        return names

    def _normalize_term(self, term: str) -> str:
        term = _ALIASES.get(term, term)
        return _stem(term)

    def _tokenize(self, text: str) -> list[str]:
        text = text.lower()
        base_tokens = re.findall(r'[a-z0-9]+', text)
        result = []
        for token in base_tokens:
            parts = token.split('_')
            for part in parts:
                normalized = self._normalize_term(part)
                if len(normalized) > 1 and normalized not in STOPWORDS:
                    result.append(normalized)
        return result


def apply_tool_cap(tools: list[dict], preferred_names: set[str], limit: int) -> list[dict]:
    """Cap the per-request tool list so providers' tool-count limits aren't hit.

    Priority: preferred (intent-group/selector hits, in original order) first,
    then everything else (core essentials, skill defs) in original order.
    Order within each tier is stable. Logs dropped tool names at warning level.
    """
    if limit <= 0 or len(tools) <= limit:
        return tools
    preferred, rest = [], []
    for t in tools:
        try:
            name = t.get("function", t).get("name", "")
        except Exception:
            name = ""
        (preferred if name in preferred_names else rest).append(t)
    capped = (preferred + rest)[:limit]
    dropped = []
    for t in (preferred + rest)[limit:]:
        try:
            dropped.append(t.get("function", t).get("name", "?"))
        except Exception:
            dropped.append("?")
    import logging
    logging.getLogger(__name__).warning(
        "Tool cap: sending %d of %d tools (limit %d); dropped: %s",
        len(capped), len(tools), limit, ", ".join(dropped[:20]))
    return capped


def max_tools_limit(cfg: dict, default: int = 100) -> int:
    try:
        return int((cfg.get("providers", {}) or {}).get("max_tools", default))
    except Exception:
        return default
