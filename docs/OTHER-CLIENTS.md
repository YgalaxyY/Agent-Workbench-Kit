# Claude Code, GitHub Copilot и прежний эксперимент Roo Code

Для Claude Code есть `CLAUDE.md` с импортом общих правил `AGENTS.md`. Процедуры в `.agents/skills` можно читать по ссылкам из карты и из выдачи помощника. Для GitHub Copilot основная точка входа репозитория — `.github/copilot-instructions.md`. Доступ к инструментам зависит от режима клиента. Эти два адаптера собраны по документации, живые проверки загрузки относятся к Codex. [Claude Code](https://code.claude.com/docs/en/memory) · [GitHub Copilot](https://docs.github.com/en/copilot/how-tos/configure-custom-instructions/add-repository-instructions)

В прежнем `Swarm-of-agents` генератор строил конфигурации для связки Roo Code и Ollama. В Agent-Workbench ту же идею разделения работы поддерживают этапы планирования, исполнения и проверки, а также профили разведчика и проверяющего. [Swarm-of-agents](https://github.com/YgalaxyY/Swarm-of-agents)
