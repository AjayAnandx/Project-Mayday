import re
from dataclasses import dataclass, field


@dataclass
class QueryIntent:
    intent: str
    confidence: float
    requires_llm: bool
    tool_choice: str
    active_sections: list[str] = field(default_factory=list)
    active_groups: list[str] = field(default_factory=list)


class QueryClassifier:

    def __init__(self):
        self._entries = [
            # File manager: find / move / copy / delete / zip / send files on the PC.
            # First so greedy build/research/system patterns don't swallow it; patterns
            # require a file-ish noun so "delete the todo" or "create a project" don't match.
            ("file", True, "auto",
             ["BASE", "PERSONALITY"],
             ["basic", "file"],
             [r"\b(find|locate|search\s+for|look\s+for|where(?:'s|\s+is))\b[^.?!]{0,50}\b(files?|folders?|directory|pdfs?|docx?|xlsx?|pptx?|photos?|pictures?|images?|videos?|invoices?|resume|downloads?)\b",
              r"\b(move|copy|rename|delete|remove|trash|erase)\b[^.?!]{0,50}\b(files?|folders?|directory|directories|pdfs?|docx?|xlsx?|photos?|pictures?|images?|videos?|downloads?|zip)\b",
              r"\b(move|copy|put|save)\b[^.?!]{0,50}\b(to|into|in)\s+(my\s+|the\s+)?(desktop|documents|downloads|pictures|videos|music|folder|drive)\b",
              r"\b(zip|unzip|compress|archive)\b",
              r"\b(send|give|get|bring|fetch|retrieve|share)\s+(me\s+)?(the\s+|my\s+|a\s+)?[^.?!]{0,40}\b(file|folder|pdf|zip)\b",
              r"\b(create|make|add|new)\s+(a\s+|an\s+)?(new\s+)?(folder|directory)\b",
              r"\b(clean\s*up|tidy|organi[sz]e|sort)\s+(my\s+|the\s+)?(files|downloads|desktop|documents|folder)\b",
              r"\bmy\s+(downloads|desktop|documents)\s+(folder|directory)\b"]),

            ("build", True, "auto",
             ["BASE", "PERSONALITY", "PROJECT", "BUILD"],
             ["basic", "project", "scaffold", "visual_test", "document", "design_mcp"],
             [r"\bbuild\s", r"\bcreate\s+(a|an)\s+(website|app|project|landing|page|site)",
              r"\bcreate\s+(a|an)\s+\w+\s+(app|project|site)\b",
              r"\bscaffold\b", r"\binit\s+(project|app|site)",
              r"\bset\s+up\s+(a\s+)?project", r"\bmake\s+(a\s+)?(website|app|site)"]),

            ("project", True, "auto",
             ["BASE", "PERSONALITY", "PROJECT"],
             ["basic", "project", "file"],
             [r"\b(resume|update|list|show)\s+(project|task)",
              r"\bproject\s+(status|note|task)", r"\badd\s+task\b",
              r"\bupdate\s+task\b", r"\bcreate_project\b", r"\blist_projects\b",
              r"\bcreate\s+project\b", r"\bnew\s+project\b",
              r"\b(continue|keep)\s+working\s+on\b",
              r"\bget\s+back\s+to\s+(working\s+on\s+)?\w+"]),

            ("todo", True, "auto",
             ["BASE", "PERSONALITY", "PROJECT"],
             ["basic", "todo"],
             [r"\b(todos?|tasks?|remind|to\s*do)\b",
              r"\bcreate\s+(a\s+)?todos?\b", r"\blist\s+(all\s+)?(todos?|tasks?)",
              r"\badd\s+(a\s+)?(todos?|tasks?|reminders?)",
              r"\bmark\s+(as\s+)?(done|complete|finished)",
              r"\bwhat\s+(do\s+I\s+need|is\s+due|tasks?)",
              # Planner (V2): delegation / waiting-on / day planning
              r"\bwaiting\s+(on|for)\b", r"\bfollow[\s-]*up\s+(with|on)\b",
              r"\bwho\s+owes\b", r"\bowes\s+me\b", r"\bdelegat(e|ed|ing)\b",
              r"\b(asked|told)\s+\w+\s+to\b", r"\bplan\s+my\s+(day|week)\b",
              r"\btime[\s-]*block\b", r"\bsnooze\b", r"\bplanner\b",
              # Everyday phrasing that fell through to `general` (Brain V2 eval).
              # First match wins, so "don't let me forget" beats memory's \bforget\b.
              r"\bdon'?t\s+let\s+me\s+forget\b", r"\b(to|on|from)\s+my\s+(list|day)\b",
              r"\bmy\s+day\s+look", r"\bwhat'?s\s+on\s+(my\s+)?(plate|list)\b",
              r"^\s*(finished|done\s+with|completed)\b"]),

            ("calendar", True, "auto",
             ["BASE", "PERSONALITY", "PROJECT"],
             ["basic", "calendar"],
             [r"\bevents?\b", r"\bcalendar\b", r"\bschedules?\b", r"\bmeetings?\b",
              r"\bappointments?\b", r"\bwhat'?s\s+(on|upcoming|happening)",
              r"\badd\s+(an?\s+)?event\b", r"\bcreate\s+(an?\s+)?event\b"]),

            ("self", True, "auto",
             ["BASE", "PERSONALITY"],
             ["basic", "self", "memory"],
             [r"\b(about yourself|who are you|what are you|what can you( do)?|what did you( do)?|"
              r"have you changed|what changed in you|"
              r"your (abilities|capabilities|tools|performance|history|version|model)|"
              r"how are you doing|whoami)\b"]),

            ("memory", True, "auto",
             ["BASE", "PERSONALITY"],
             ["basic", "memory", "conversation"],
             [r"\bremember\b", r"\brecall\b", r"\bforget\b",
              r"\bwhat\s+(do\s+you\s+know|did\s+I\s+say)",
              r"\btell\s+me\s+about\b", r"\bstore\s+(this|that)\b"]),

            ("system", True, "auto",
             ["BASE", "PERSONALITY"],
             ["basic", "system"],
             [r"\bopen\s+(app|application|program|chrome|notepad|calculator)",
              # "open spotify" / "launch zoom" (whole message is the command; not files)
              r"^\s*(open|launch|start)\s+(?!(the|my|a|this|that)\b)[a-z][\w.-]{1,30}\s*$",
              r"\btoo\s+(loud|quiet|soft)\b", r"\b(turn|crank)\s+(it\s+)?(up|down)\b",
              r"\bmute\b",
              r"\bclose\s+(app|application)",
              r"\bvolume\s+(up|down|set|mute|0[-\s]?100)",
              r"\bset\s+volume\b", r"\bwhat(\'s| is)\s+(my\s+)?volume\b",
              r"\bclipboard\b", r"\bcopy\s+(to\s+)?clipboard",
              r"\bsystem\s+info\b", r"\bsystem\s+information\b"]),

            ("video_tutorial", True, "auto",
             ["BASE", "PERSONALITY", "PROJECT", "BUILD", "RESEARCH"],
             ["basic", "music", "research"],
             [r"\btutorial\b", r"\bhow\s+to\b", r"\bexplained\b", r"\blecture\b", r"\bcourse\b",
              r"\bLLM\b", r"\bevaluation\b", r"\bbenchmark\b", r"\bRAG\b",
              r"\battention\s+is\s+all\s+you\s+need\b", r"\btransformer\b.*\b(paper|model|explained)\b",
              r"\brecommend.*video\b", r"\bwhich.*video.*best\b", r"\bbest.*video\b",
              r"\bplay\b.*\b(tutorial|explained|lecture|course|video)\b"]),

            ("music", True, "auto",
             ["BASE", "PERSONALITY", "PROJECT"],
             ["basic", "music"],
             [r"\bplay\s+(song|music|track|radio|mood)",
              r"\bplay\b.*\b(song|track|music)\b",
              r"\bplay\s+\w+",
              r"\bqueue\b", r"\bque\b", r"\b(songs?|music|tracks?|listen)\b", r"\badd\s+(to\s+)?queue\b",
              r"\b(add|put|line\s+up)\b.*\bnext\b", r"\bplay\b.*\bnext\b", r"\bup\s+next\b",
              r"\bwhat'?s?\s+trending\b", r"\bwhat\s+is\s+trending\b", r"\bdiscover\s+(trending|songs|music)",
              r"\bmy\s+top\s+songs\b", r"\btop\s+songs\b", r"\bmost\s+played\b",
              r"\bmood\s*(music|playlist)?\b", r"\bvibe\b", r"\bsomething\s+chill\b", r"\bsomething\s+focus\b",
              r"\bradio\b", r"\btrending\b", r"\bviral\b.*\bsong\b", r"\bnew\s+songs\b",
              r"\bchill\b.*\bmusic\b", r"\bfocus\b.*\bmusic\b", r"\bparty\b.*\bmusic\b", r"\bworkout\b.*\bmusic\b"]),

            ("email", True, "auto",
             ["BASE", "PERSONALITY", "PROJECT"],
             ["basic", "gmail"],
             [r"\bemail\b", r"\bmail\b", r"\bgmail\b", r"\binbox\b",
              r"\bsend\b.*\b(email|mail)\b", r"\bemail\b.*\bto\b",
              r"\breply\b.*\bemail\b", r"\bdraft\b.*\bemail\b",
              r"\bunread\b.*\b(mail|email|inbox|messages)\b",
              r"\bapprove\b", r"\bsend\s+it\b", r"\bgo\s*ahead\b.*\bsend\b"]),

            ("places", True, "auto",
             ["BASE", "PERSONALITY", "PROJECT"],
             ["basic", "maps"],
             [r"\bnear\s+me\b", r"\bnearby\b", r"\bhow\s+long\s+(to|till|until)\b",
              r"\btraffic\b.*\bto\b", r"\btraffic\s+(to|on|near)\b",
              r"\bbest\s+route\b", r"\bhow\s+(do\s+I\s+)?(get|go|reach)\b",
              r"\bi\s+need\s+to\s+go\b", r"\btop\s+rated\b", r"\bopen\s+now\b",
              r"\bcafes?\b", r"\brestaurants?\b", r"\bhotels?\b", r"\bhospitals?\b",
              r"\babout\s+(this|that|the)\s+place\b", r"\bplan\s+(my|a)\s+(trip|day|rounds)\b",
              r"\bquickest\b", r"\bnearest\b", r"\bmaps?\b", r"\bdirections?\b",
              r"\bleave\s+(now|by|at)\b", r"\bcommute\b", r"\bto\s+work\b", r"\bto\s+home\b"]),

            ("deep_learn", True, "auto",
             ["BASE", "PERSONALITY", "PROJECT", "BUILD", "RESEARCH", "DATA"],
             ["basic", "research", "data", "project"],
             [r"\blearn\s+(fully\s+)?about\b", r"\blearn\s+.*\bfully\b", r"\bmaster\b.*\b(fluid|thermo|mechanics|physics|chemistry|math)",
              r"\bdeep\s*dive\b", r"\bfor\s+1\s*day\b", r"\bfluid\s*mechanics\b", r"\bthermodynamics\b",
              r"\bstudy\s+in\s+depth\b", r"\bunderstand\s+.*\bfully\b"]),

            ("research", True, "auto",
             ["BASE", "PERSONALITY", "PROJECT", "BUILD", "RESEARCH", "DATA"],
             ["basic", "research", "data", "project"],
             [r"\bresearch\b", r"\binvestigate\b", r"\bfind\s+out\s+about\b",
              r"\blook\s+into\b", r"\bstudy\b", r"\banaly[sz]e\b", r"\banalysis\b", r"\bsurvey\b",
              r"\bstudies\b", r"\bliterature\b", r"\bwhat\s+does\s+(the\s+)?(research|science|evidence)\s+say\b",
              r"\bmarket\s+size\b", r"\bcompetitors?\b",
              r"\bgrowth\b", r"\btrend\b", r"\bover\s+time\b", r"\bcompare\b",
              r"\bversus\b", r"\bvs\.?\b", r"\bstatistics\b", r"\bchart\b"]),





            ("weather", True, "auto",
             ["BASE", "PERSONALITY", "WEATHER"],
             ["basic"],
             [r"\bweather\b", r"\bforecast\b", r"\brain\b",
              r"\btemperature\b", r"\bhumidity\b",
              r"\bhow\s+(hot|cold|warm)\b"]),

            ("simple_qa", True, "none",
             ["BASE", "PERSONALITY"],
             ["basic"],
             [r"\bwhat\s+(time|date|day)\b",
              r"\bwho\s+(are|made|created)\s+(you|mayday)",
              r"\bhow\s+(do\s+you|does\s+this|are\s+you)\b",
              r"\bwhere\s+(am\s+I|is)\b",
              r"\bwhy\s+(is|are|do|does)\b",
              r"\bcan\s+you\s+(help|tell|explain|show)\b"]),

            ("greeting", False, "none",
              ["BASE", "PERSONALITY"],
              [],
             [r"^(hi|hello|hey|yo|sup|howdy|good\s+(morning|afternoon|evening))[\s!.]*$",
              r"^(thanks|thank\s+you|ty|thx)[\s!.]*$",
              r"^(ok(ay)?\s*,?\s*)?(thanks|thank\s+you|thx|cool|great|nice|perfect|awesome)"
              r"[\s,!.]*(that|this|it)?\s*(helped|helps|works|worked|was\s+(great|helpful))?[\s!.]*$",
              r"^(bye|goodbye|cya|see\s+ya)[\s!.]*$",
              r"^what'?s\s+up[\s?!]*$",
              r"^how\s+(are\s+you|it\s+going)[\s?!]*$"]),
        ]

    def classify(self, text: str, is_first_message: bool = False) -> QueryIntent:
        text = text.strip()

        if is_first_message:
            return QueryIntent(
                intent="general",
                confidence=1.0,
                requires_llm=True,
                tool_choice="auto",
active_sections=["BASE", "PERSONALITY", "PROJECT", "BUILD", "RESEARCH", "DATA", "WEATHER"],
                active_groups=self._all_groups(),
            )

        for intent_name, requires_llm, tool_choice, sections, groups, patterns in self._entries:
            matches = sum(1 for p in patterns if re.search(p, text, re.I))
            if matches > 0:
                confidence = min(1.0, 0.3 + matches * 0.35)
                return QueryIntent(
                    intent=intent_name,
                    confidence=confidence,
                    requires_llm=requires_llm,
                    tool_choice=tool_choice,
                    active_sections=list(sections),
                    active_groups=list(groups),
                )

        return QueryIntent(
            intent="general",
            confidence=0.8,
            requires_llm=True,
            tool_choice="auto",
            active_sections=["BASE", "PERSONALITY", "PROJECT", "BUILD", "RESEARCH", "WEATHER"],
            active_groups=self._all_groups(),
        )

    def _all_groups(self) -> list[str]:
        return [
            "basic", "todo", "calendar", "memory", "conversation",
            "system", "file", "project", "scaffold", "visual_test",
            "document", "screenshot", "notification", "design_mcp",
            "git", "github", "browser", "fetch",
            "research", "data", "music", "gmail", "maps",
        ]
