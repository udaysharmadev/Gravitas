# GRAVITAS

**Make AI coding agents more reliable.**

GRAVITAS is an open-source, model-agnostic reliability runtime for coding agents. It gives a task explicit scope and acceptance criteria, checks tool actions against policy, records validator runs, and requires fresh evidence before verified completion.

GRAVITAS changes the engineering process, not model weights.

[![CI](https://github.com/udaysharmadev/Gravitas/actions/workflows/gravitas.yml/badge.svg)](https://github.com/udaysharmadev/Gravitas/actions/workflows/gravitas.yml) [![skills.sh](https://skills.sh/b/udaysharmadev/gravitas)](https://skills.sh/udaysharmadev/gravitas) [![License: MIT](https://img.shields.io/badge/license-MIT-2563EB.svg?style=flat-square)](LICENSE) [![Status: research preview](https://img.shields.io/badge/status-research%20preview-D97706.svg?style=flat-square)](docs/production-readiness.md)

> Research preview: comparative performance is not yet measured.

## What Gravitas does

A task contract names the objective, allowed write scope, acceptance criteria, and validators. The policy engine checks actions before they run. Validators execute their declared commands, and the runtime records hash-linked evidence. A completion gate checks that each required result is present, current, and tied to the task.

| Invariant | Runtime behavior |
|---|---|
| Ground before editing | Existing files must be read before they are changed. |
| Keep changes in scope | Writes outside the contract's declared scope are denied where the host exposes the action. |
| Verify the task | Each acceptance criterion needs a fresh PASS from its assigned validator. |
| Learn from failures | An identical failed action is blocked until its diagnosis, context, or strategy changes. |
| Keep criteria visible | The contract and evidence ledger show which requirements remain incomplete. |
| Mark uncertainty | Missing or unverifiable evidence cannot be reported as a verified pass. |

Planning scales with task risk. `gravitas decide --signals '{...}'` emits a machine-readable decision with reason codes. It can choose direct execution, compact or deep planning, or a replan after new evidence.

## Getting started

**Core skill for Antigravity**

```bash
npx skills add udaysharmadev/Gravitas --skill gravitas --agent antigravity --yes
python3 .agents/skills/gravitas/scripts/doctor.py
```

**Antigravity hooks**

```bash
git clone --depth 1 https://github.com/udaysharmadev/Gravitas.git
cd Gravitas
bash scripts/build-native-bundle.sh
agy plugin install "$PWD/dist/gravitas-antigravity"
agy plugin validate "$PWD/dist/gravitas-antigravity"
```

**OpenCode**

```bash
cd your-project
gravitas init --host opencode --profile balanced
gravitas doctor
gravitas validators --root . --depth targeted
```

The Core skill provides portable procedures. Native hooks and the OpenCode shim add host-level checks; their enforcement and completion capabilities differ. See [installation](docs/install.md), [quickstart](docs/quickstart.md), and [host capabilities](docs/hosts.md) for setup, updates, and removal.

## How a task is checked

```mermaid
flowchart LR
  A[Task contract] --> B[Host tool action]
  B --> C{Policy}
  C -->|deny| D[Explain the boundary]
  C -->|allow| E[Run declared validator]
  E --> F[Append evidence]
  F --> G{Fresh PASS for each criterion?}
  G -->|No| H[Continue or report unverified]
  G -->|Yes| I[Verified completion]
```

Validator evidence includes the declared command, criterion, exit status, timestamp, and repository snapshot. Later writes make an earlier PASS stale. Hash-linked ledgers and a user-local anchor make edits detectable while the anchor remains outside the changed files.

## Host support

| Capability | Core skill | Antigravity Native | OpenCode |
|---|---|---|---|
| Task and planning guidance | Instructions | Instructions and hooks | Instructions and policy shim |
| Write and scope checks | Instructions only | PreToolUse hook | `gravitas guard` plus host permissions |
| Evidence ledger | Manual workflow | Automatic | CLI-assisted |
| Completion gate | Skill procedure | Automatic Stop hook | Manual through CLI |

Host hooks are workflow controls. They are not operating-system sandboxes. The Antigravity plugin and OpenCode integration have separate payload and lifecycle boundaries; see [hosts](docs/hosts.md) and [security limits](SECURITY.md).

Gravitas began with Gemini in Antigravity. Its shared contract and policy model now supports more than one host. The project makes no claim that it changes Gemini's model weights or matches another model's performance.

## Research and project results

Research on coding-agent systems motivates measuring the full execution setup:

- [SWE-agent](https://arxiv.org/abs/2405.15793) studies how an agent-computer interface affects repository navigation, code editing, and test execution.
- [Harness-Bench](https://arxiv.org/abs/2605.27922) evaluates model-and-harness configurations across 106 tasks and 5,194 trajectories, reporting variation in completion, process quality, efficiency, and failure behavior.
- [The Scaffold Effect](https://arxiv.org/abs/2607.22585) reports that harness choice can change token cost per solved task substantially even when paired pass-rate differences are small.
- [Agentic Harness Engineering](https://arxiv.org/abs/2604.25850) tests an observability-driven harness-evolution loop and reports gains from changes to tools, middleware, and memory in its evaluated setup.

These are independent studies. They motivate Gravitas's focus on tool policy, execution traces, and measured model-harness configurations; they do not measure Gravitas.

The 2026 [project review](docs/project-review-2026-11-03.md) reproduced and repaired three integrity failures: a newer validator failure could be hidden by an older PASS, contradictory benchmark records could be counted as successful, and synthetic smoke runs could pass publication eligibility. Regression tests now cover those cases. A separate [offline repository fixture](benchmarks/repository_tasks/evidence_freshness/README.md) makes one historical Gravitas bug reproducible without a model call.

The benchmark registry contains **48 registered task specifications across 10 planned lanes**. The model runner currently exercises five synthetic fixtures; harvested specifications do not yet execute their pinned repositories. No eligible comparative model results have been collected. Methodology and release gates are documented in [Benchmark Methodology](docs/benchmark.md) and [production readiness](docs/production-readiness.md).

## Community

Gravitas began as an open-source effort in India. The [community page](COMMUNITY.md) preserves the 19 original Instagram reel links shared with the project.

## Contributors

| [![Uday Sharma](https://github.com/udaysharmadev.png?size=100)](https://github.com/udaysharmadev) | [![Devansh Singh](https://github.com/devuuuxd.png?size=100)](https://github.com/devuuuxd) | [![Manan Bharti](https://github.com/mananbharti.png?size=100)](https://github.com/mananbharti) | [![Rudra Makwana](https://github.com/RudraMakwana257.png?size=100)](https://github.com/RudraMakwana257) | [![Neel Dharmendra](https://github.com/Neel-2606.png?size=100)](https://github.com/Neel-2606) | [![Ankit Tiwari](https://github.com/ankitkumartiwari-web.png?size=100)](https://github.com/ankitkumartiwari-web) | [![Pasit Nusso](https://github.com/montionugera.png?size=100)](https://github.com/montionugera) |
|:---:|:---:|:---:|:---:|:---:|:---:|:---:|
| [Uday Sharma](https://github.com/udaysharmadev) | [Devansh Singh](https://github.com/devuuuxd) | [Manan Bharti](https://github.com/mananbharti) | [Rudra Makwana](https://github.com/RudraMakwana257) | [Neel Dharmendra](https://github.com/Neel-2606) | [Ankit Tiwari](https://github.com/ankitkumartiwari-web) | [Pasit Nusso](https://github.com/montionugera) |
| maintainer | shell-injection hardening (#1) | init safety, classifier and policy/gate hardening | evidence freshness and shell hardening | shell classifier fixes (#34–#36) | gate/contract hardening and Windows portability | PR #82 |

<br />

## Documentation

[Quickstart](docs/quickstart.md) · [Concepts](docs/concepts.md) · [Hosts](docs/hosts.md) · [Configuration](docs/configuration.md) · [Benchmark methodology](docs/benchmark.md) · [Install and troubleshooting](docs/install.md) · [Contributing](docs/contributing.md) · [Research foundations](docs/research.md) · [Architecture decisions](docs/adr/) · [Security policy](SECURITY.md)

## Contributing

Code, documentation, host compatibility checks, and licensed benchmark tasks are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a change; include a regression test for confirmed bugs and report the checks that ran.

## Citation

Use [CITATION.cff](CITATION.cff) and pin a commit until a versioned release and archived benchmark dataset exist.

## License

[MIT](LICENSE) © Uday Sharma.
