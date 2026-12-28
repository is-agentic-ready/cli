# The AI-ready CLI manifesto

Seven principles and twenty-six rules for command-line tools that agents and people can rely on.

Read it at **[cli.isagenticready.com](https://cli.isagenticready.com)**, in [English](https://cli.isagenticready.com/) or in [French](https://cli.isagenticready.com/fr/).

- [MANIFESTO.md](MANIFESTO.md) and [MANIFESTO.fr.md](MANIFESTO.fr.md): the text, in both languages
- [skill/audit-cli](skill/audit-cli/SKILL.md): a skill to review a tool, with a script that collects evidence in a sandbox
- [rfc](rfc): the same rules in the format of the IETF, as [text](rfc/draft-legrand-agent-ready-cli-00.txt), [HTML](https://cli.isagenticready.com/rfc/draft-legrand-agent-ready-cli-00.html) and [XML](rfc/draft-legrand-agent-ready-cli-00.xml), not submitted

## Try the script

It needs Python 3.9 or later, on macOS or Linux. With `--plan`, it only lists the runs:

```sh
skill/audit-cli/scripts/check-cli --plan skill/tests/fixtures/good
skill/audit-cli/scripts/check-cli skill/tests/fixtures/good
```

Exit codes: 0 no rule failed, 1 at least one failed, 2 bad usage, 3 not finished.

## Contribute

[Open an issue](https://github.com/is-agentic-ready/cli/issues) with a command, what you expected, what happened, and the rule it concerns.

The checks in `SKILL.md` are copied from `MANIFESTO.md`: change a rule there.

## License

Texts under [CC BY 4.0](LICENSE), code in `skill/` under [Apache 2.0](skill/audit-cli/LICENSE).
