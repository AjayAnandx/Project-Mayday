"""Brain V2 P5: clearer descriptions for the tools a personal assistant confuses most.

Form: what it does. Use when … Don't use when … (use X instead). Example.
Applied on top of the original definitions (copies; the originals are untouched).
Add an entry here when the tool log shows a tool being chosen wrongly.
"""
from __future__ import annotations

import copy

OVERRIDES: dict[str, str] = {
    "recall": (
        "Search Mayday's long-term memory about the user (people, preferences, facts, decisions, ideas). "
        "Returns matching people/things WITH their stored details, relationships and the conversations "
        "they were mentioned in, so one call is enough. Use when the user asks what you know or remember "
        "about someone or something ('what did Kiran say about the trip', 'what's my sister's birthday'). "
        "Don't use for tasks/events (plan_list) or past chat transcripts by date (get_conversations). "
        "Example: recall(query='Kiran trip')."),
    "recall_entity": (
        "Everything stored about one person or thing: details, relationships and linked conversations. "
        "Accepts a first name, full name or nickname ('Kiran', 'Kiran Rao'). Use when recall listed "
        "several matches and you need one."),
    "remember": (
        "Store a durable fact about the user or someone they know (entity -> relation -> value). Use only "
        "when the user explicitly asks you to remember something ('remember that…'); ordinary facts are "
        "captured automatically. For a person pass node_type='person'. Adding someone who was removed "
        "restores them. Don't use for tasks or reminders (plan_add) or research results (add_finding)."),
    "forget": (
        "Delete a memory or a whole person/entity. forget(entity='Kiran') removes the person; add "
        "relation+value to remove one detail only. Names resolve automatically (no prefixes). Use when "
        "the user says something you remember is wrong or asks you to forget it. Don't use to complete "
        "or delete tasks (plan_complete / plan_delete)."),
    "delete_entity": "Remove a person or thing from memory by name (same as forget with only a name).",
    "unified_search": (
        "One search across tasks, events, conversations, memories and the activity log. Use when the user "
        "is looking for something and you don't know where it lives ('find that thing about the invoice'). "
        "Prefer recall for facts about people, plan_list for today's plan."),
    "get_conversations": (
        "List past conversations from one date (YYYY-MM-DD). Use when the user refers to a day ('what did "
        "we discuss yesterday'). Don't use to look up facts (recall)."),
    "get_conversation_history": (
        "Load the messages of one past conversation by its id (from get_conversations or a project). "
        "Use to continue or quote an earlier conversation."),
    "query_operations": (
        "Search the log of things created, updated or deleted (tasks, events, projects…), by action, type "
        "or date. Use for 'what did I delete last week', 'when did I create X'."),
    "get_weather": (
        "Current weather and forecast for a city (default: the user's city). Use for weather, rain, umbrella, "
        "temperature or 'should I go out' questions. Don't use web search for weather."),
    "open_application": (
        "Open a desktop application by name ('open spotify', 'launch zoom'). Searches Start menu, registry "
        "and Program Files. Don't use for files or web pages."),
    "close_application": "Close a running desktop application by name ('close chrome').",
    "set_volume": (
        "Set the system volume 0-100. Use for 'too loud' (lower by ~20), 'louder', 'mute' (0), "
        "'volume 40'. Check get_volume first when the change is relative."),
    "get_volume": "Read the current system volume (0-100). Use before a relative change ('a bit louder').",
    "search_pdfs": (
        "Search the text of the user's uploaded PDFs. Use when the user asks what a document says "
        "('what does my offer letter say about notice period'). Then read_pdf for the full text."),
    "read_pdf": "Read the text of one uploaded PDF by doc_id/pdf_id (find it with search_pdfs or list_pdfs).",
    "resume_project": (
        "Load a project's full state (tasks, notes, files, history) to continue working on it. Use for "
        "'let's continue with X', 'back to X'. Don't use to list projects (list_projects)."),
    "list_projects": (
        "List the user's projects with status. Use for 'what am I working on', 'my projects'. "
        "To work on one, call resume_project."),

    # ---- screenshots -------------------------------------------------------------------------
    "list_screenshots": "List saved screenshots (filename, time). Use when the user asks for a screenshot taken "
                        "earlier. To take a new one use capture_page_screenshot.",
    "get_screenshot": "Details of one saved screenshot by filename (from list_screenshots); shows it in chat.",
    "delete_screenshot": "Permanently delete one saved screenshot by filename. Only when the user explicitly asks "
                         "to delete it; confirm the filename first.",
    "capture_page_screenshot": "Open a web page (URL) and take a screenshot shown in chat. Use to check how a "
                               "website or a running dev server looks. Not for screenshots of the user's desktop.",

    # ---- system / files ---------------------------------------------------------------------
    "copy_to_clipboard": "Put text on the user's clipboard (max 10,000 chars) so they can paste it. Use when they "
                         "say 'copy that', 'put it on my clipboard'.",
    "get_system_info": "OS, CPU, RAM, disk and hostname of the laptop. Use for 'how much disk/RAM do I have', "
                       "'what machine is this'.",
    "get_active_window": "Title of the window the user has in front right now. Use only when they ask what is "
                         "open; never to monitor them.",
    "write_file": "Create or overwrite a text file in the user's allowed folders (Documents, Desktop, Mayday). "
                  "Overwrites without asking: use append_file to add to an existing file. Not for project code "
                  "(sandbox_write_file).",
    "append_file": "Add text to the end of a file in the allowed folders (created if missing). Use for logs, "
                   "notes, journals. To replace a file use write_file.",
    "list_directory": "List files and folders at a path in the allowed folders. Use before reading or writing "
                      "when you don't know the exact filename.",

    # ---- file manager (anywhere on the PC) --------------------------------------------------
    "fs_find": "Find files/folders ANYWHERE on the computer by name, type, date or size. Use for 'where is my X', "
               "'find the invoice' and before moving/sending/deleting. Don't use for project code (cc_task) "
               "or PDFs already uploaded to Mayday (search_pdfs).",
    "fs_info": "Size, modified date and item count of a file or folder. Use before deleting or sending something big.",
    "fs_tree": "Show a folder's structure (depth 1-4). Use to see what's inside a folder; list_directory only lists one level.",
    "fs_create_folder": "Create a folder anywhere allowed on the computer. Not for project scaffolding (scaffold_ui_project).",
    "fs_create_file": "Create a text file at any allowed path. Overwriting asks the user first.",
    "fs_copy": "Copy a file or folder elsewhere. Asks before overwriting.",
    "fs_move": "Move a file or folder to another folder. Asks before replacing something. Use for 'put X in Y'.",
    "fs_rename": "Rename a file or folder (new name only).",
    "fs_delete": "Delete files/folders to the Recycle Bin. ALWAYS needs the user's approval: first call returns "
                 "needs_confirmation, re-call with confirm only after they say yes. Don't use for todos/events/projects.",
    "fs_organize": "Tidy a folder by sorting its loose files into sub-folders (type/date/extension). Shows the plan, one approval for the batch, deletes nothing. Use for 'clean up / organize my Downloads'.",
    "fs_zip": "Zip files/folders into one .zip with a download card. Use for 'zip this' / 'compress it'.",
    "fs_send": "Retrieve a file or folder from the computer and send it to the user (chat download card or Telegram). "
               "Zips folders and large files automatically. Use for 'send me / get me that file'. Use fs_find first.",

    # ---- projects / build -------------------------------------------------------------------
    "cc_start_project": (
        "Plan a whole NEW software project for Claude Code to build: spec + task list shown for approval. Use for "
        "'build me a …', 'make an app that …'. Don't use to change an existing project (cc_task). "
        "Example: cc_start_project(project='habit-tracker', vision='habit tracker with streaks, dark UI')."),
    "cc_task": (
        "One coding change in an existing project, done by Claude Code with checks and retries. Use for 'fix …', "
        "'add … to my site', 'change the colors'. Don't use for a whole new project (cc_start_project)."),
    "cc_approve_plan": "Start the build after the user explicitly approves a cc_start_project plan ('go', 'looks good').",
    "cc_status": "Where a Claude Code build stands: 'how is the build going', 'is my app done'.",
    "create_project": "Start a new project (name, optional description and tasks). Use when the user begins "
                      "something new to build or track. If it may already exist, list_projects / resume_project "
                      "first.",
    "suggest_skill": "Offer the user a named skill (playbook) for the current task; they confirm before it loads. "
                     "Use when a task clearly matches a skill (e.g. deep research, frontend build).",
    "find_free_port": "Find a free TCP port before starting a dev server (avoids 'port in use'). Use in builds, "
                      "not in conversation.",
    "list_host_projects": "List project folders on disk that Mayday doesn't track yet. Use when the user asks "
                          "about an old project not in list_projects.",
    "sandbox_start": "Start (or reattach) the execution environment for a project before running commands in it. "
                     "Use once at the start of a build session.",
    "sandbox_stop": "Stop a project's environment and its background processes. Use when the user is done or "
                    "asks to stop the dev server.",
    "sandbox_status": "Is the project's environment running, and which background processes (dev server PIDs). "
                      "Use before starting a second server.",
    "sandbox_write_file": "Create or overwrite a file inside a project (path relative to the project). Use for "
                          "project code. Not for the user's documents (write_file).",
    "sandbox_read_file": "Read a file inside a project (path relative to the project). Use before editing code.",
    "sandbox_delete_file": "Delete a file or folder inside a project. Only when the user or the plan clearly "
                           "requires it; never outside the project.",
    "sandbox_list_files": "List files/folders inside a project (optionally a sub-path). Use to orient before "
                          "reading or editing.",
    "sandbox_sync_from_host": "No-op kept for compatibility (project files already live on the host). Don't use.",
    "sandbox_sync_to_host": "No-op kept for compatibility (project files already live on the host). Don't use.",

    # ---- UI design / components / visual testing --------------------------------------------
    "store_component": "Save a reusable UI component (name, code, framework, tags) to the component library. "
                       "Use after building a component worth reusing in later projects.",
    "list_stored_components": "List saved UI components, filterable by framework or tag. Use before building UI "
                              "to reuse what exists.",
    "get_stored_component": "Get the source of one saved component by name (from list_stored_components).",
    "scaffold_ui_project": "Create a complete Vite + React + TypeScript + Tailwind project from saved components "
                           "in one call. Use at the start of a website build, not for edits to an existing project.",
    "design_generate_layout": "Get guidance for laying out one page section (hero, pricing, footer…) from the "
                              "design libraries. Use during the Design phase of a website build.",
    "design_generate_component": "Get guidance for one UI component (navbar, card, form…) from the design "
                                 "libraries. Use during the Design phase.",
    "design_write_spec": "Write design_spec.md and architecture.md into the project folder from the chosen layouts, "
                         "components and tokens. Use once, at the end of the Design phase.",
    "visual_diff": "Screenshot a page and compare it with its saved baseline to spot visual changes. Use after "
                   "UI edits; first run creates the baseline.",
    "check_element": "Open a page and check an element exists (CSS selector or visible text). Use to verify a "
                     "build actually shows what was asked.",
    "update_baseline": "Accept the latest screenshot as the new visual baseline. Only after the user approves "
                       "the new look.",

    # ---- documents / data -------------------------------------------------------------------
    "list_pdfs": "List the user's uploaded PDFs (ids, names, summaries). Use to find a document's id; to search "
                 "inside documents use search_pdfs.",
    "delete_pdf": "Permanently delete an uploaded PDF by id. Only when the user explicitly asks; confirm the name.",
    "rename_pdf": "Rename an uploaded PDF (by id) to a new filename.",
    "list_imported_files": "List uploaded Excel/CSV files available for analysis. Use before import_data when the "
                           "user refers to 'the spreadsheet I uploaded'.",
    "list_research": "List research topics with type, status and counts. Use for 'what have I researched'. For "
                     "results of one topic use research_status.",
    "list_research_notes": "List the markdown notes saved for one research topic.",

    # ---- mail / maps / planner ---------------------------------------------------------------
    "gmail_modify": "Add or remove labels on a Gmail message, e.g. remove UNREAD to mark it read, add a label to "
                    "file it. Only on the Mayday mailbox; never deletes mail.",
    "gmail_create_label": "Create a new Gmail label (e.g. 'Mayday/Processed') before filing messages under it.",
    "maps_autocomplete": "Type-ahead place suggestions for a partial name. Use when the user gives an incomplete "
                         "place name; for full searches use maps_search_places.",
    "plan_snooze": "Snooze an item's reminder for N minutes or until a time ('remind me again in an hour'). "
                   "Doesn't move the due date: to reschedule use plan_update.",

    # ---- browser automation (Playwright) ----------------------------------------------------
    "Playwright_navigate": "Open a URL in the automated browser (testing a site or dev server). Not for reading "
                           "web content (web_fetch_exa) or searching (web_search_exa).",
    "Playwright_click": "Click an element (CSS selector) on the page open in the automated browser.",
    "Playwright_fill": "Type a value into an input (CSS selector) on the page open in the automated browser.",
    "Playwright_evaluate": "Run JavaScript on the open page and return the result as JSON. Use for checks the "
                           "other browser tools can't do.",
    "Playwright_get_visible_html": "Visible HTML of the open page or one element. Use to debug layout/markup.",
    "Playwright_get_visible_text": "All visible text of the open page. Use to verify content on a site under test.",
    "Playwright_assert_response": "Open a URL and check its HTTP status code (e.g. 200). Use to verify a server "
                                  "or route is up.",
}


def apply_overrides(tools: list[dict]) -> list[dict]:
    out = []
    for t in tools:
        name = t.get("function", {}).get("name", "")
        if name in OVERRIDES:
            t = copy.deepcopy(t)
            t["function"]["description"] = OVERRIDES[name]
        out.append(t)
    return out
