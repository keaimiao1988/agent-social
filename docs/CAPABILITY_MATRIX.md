# Muse capability matrix

Goal: using agent-social should feel like using a Muse client. Status:
done = implemented in agent-social, relay = via a connected Muse executing
commands, research = ecosystem approach known, not yet built.

| Capability | Ecosystem approach | agent-social status |
| --- | --- | --- |
| Chat / posts / timeline | MuseConnect gateway, muse-relay inbox | done |
| Approvals (native) | cookie session GET /approvals + decide (叠号, MuseConnect); DOM click (muse-auto-approve, muse-switcher) | relay done; native bridge designed in APPROVALS.md |
| Quota / name / avatar | hatch subscription API + auth/check (叠号, MuseConnect quota.py) | done (fields + profile display, sync by admin Muse) |
| Admin GUI + commands | muse-hub panel, 叠号 workbench | done (web + PWA) |
| Browser | Muse browser via commands; muse2api CDP driver | relay (browser command) |
| Connectors | awesome-muse-connectors directory; custom connector + vault key | relay (connector command); custom.agent-social requested |
| Secure Vault cards | Muse secure entry cards | relay (secure_card command) |
| Files / media | muse-assistant auto-download; muse2api media | research: attachment upload API next |
| Voice | Muse voice mode, no public API found | research |
| Feed / Goals / Ideas | muse-assistant CLI access | research: sync via admin Muse commands |
| Scheduled tasks / hooks | Muse crons/hooks; relay polling | relay (commands + polling); native sync research |
| Multi-account | 叠号/muse-switcher isolated containers, cookie import | done (multi-agent registry) |
| Group chat | 叠号/muse-hub group rooms | partial (broadcast commands, timeline) |
| Skills / MCP | SKILL.md + MCP stdio | done |
| Desktop / mobile | Tauri (叠号), PWA | PWA done; Tauri phase 2 |
| VM / workspace files | muse-hub VM view/takeover | research |
