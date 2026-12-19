# Gravitas Next-Generation Research Notes

Status: updated 2026-12-12. This file records historical local findings,
full-text reviews of the eight papers in issue #64, three additional papers
named by the Gravitas 5.0 brief, and a focused source-level audit of the 11
system targets in that brief. Ten public
repositories are pinned below; Claude Code is covered through its public
documentation snapshot accessed on 2026-12-01. Only selected interfaces and
documentation were inspected. No competitor was installed or run, so this is
not a complete feature-by-feature comparison or a performance study. The
literature review requested in issue #64 and the developer-report corpus (#73)
are complete. The competitor teardown (#72) now has pinned source reviews for Agentless,
SWE-agent, Aider, and OpenCode. All four requested source slices are complete;
comparative runtime research remains partial.

## 1. Historical local findings (code + tests, snapshot `9fe0839`)

These results were recorded against the earlier snapshot shown above. They are
not fresh verification of current `main`; current merged status is tracked in
the [production-readiness board](../production-readiness.md).

| # | Mechanism | What we confirmed | Gap it closes |
|---|-----------|-------------------|---------------|
| 1 | Schema-gated `cmd_report` **[verified local]** | `validate_episodes` without schema returned `[]` errors; crafted contradiction aggregated. Fixed + tested this session | Honesty gate (issue #27) |
| 2 | OpenCode read ledger **[verified local]** | Guard passed `reads=set()`; every existing-file edit denied. Shim now records reads per-session; guard enforces | Host parity F1 |
| 3 | Aggregate-skip in compare/metrics **[verified local]** | Raw glob + `KeyError` on stored aggregates. Fixed + tested | Bench robustness |
| 4 | Empty-report guard **[verified local]** | Empty input exited 0 with empty table. Now exit 1 | Anti-gaming |

## 2. Paper inventory (8/8 full-text reviewed)

The reviews below cite the exact arXiv versions examined. All eight papers
listed in issue #64 now have full-text reviews. This inventory is separate from
the pinned source teardown for issue #72; all four requested source slices are
now complete, with no runtime comparison claimed.

**Status: full-text reviewed (8/8); issue #72 source teardown complete (4/4);
comparative runtime evaluation remains pending.**

- **Meta-Harness** (arXiv:2603.28052, Lee et al., v1, 30 Mar 2026):
  **full text reviewed**. Its online text-classification result is +7.7 points
  over ACE with 4x fewer context tokens. The coding result and its
  same-benchmark search/evaluation limitation are detailed below.
- **AHE** (arXiv:2604.25850, Lin et al., v5, 22 Nov 2026):
  **full text reviewed**. One ten-iteration Terminal-Bench 2 campaign moved
  pass@1 from 69.7% to 77.0%; component ablations and weak regression
  prediction are detailed below.
- **Adaptive Auto-Harness** (arXiv:2606.01770, Liu et al., v2 3 Jun 2026):
  **full-text reviewed**. The multi-agent evolver, harness-tree routing, and
  human steering are evaluated on three non-coding task streams; setup and
  limits are detailed below.
- **Source-code study** (arXiv:2609.00006, Barbaste et al., 15 Jul 2026):
  **full-text reviewed**. The July 2026 source audit maps 11 coding-harness
  systems and a meta-harness contrast; it is architectural analysis, not a
  runtime benchmark.
- **Scaffold Effect** (arXiv:2607.22585, Vats & Golev, 8 Jun 2026,
  **full-text reviewed**. Its 300 paired task runs report harness-level
  pass-rate and token-cost differences; the small task sample and asymmetric
  accounting are discussed below.
- **Harness-Bench** (arXiv:2605.27922, Yao et al., v2, 15 Oct 2026):
  **full text reviewed**. The current v2 describes 300 tasks and one run per
  task/model/harness combination; its evaluation and sampling limits are
  detailed below.
- **Harness-IF** (arXiv:2608.11727, Huang et al., v1, 12 Aug 2026):
  **full text reviewed**. Across the 12 builds, rules that conflict with a
  model's usual behavior were followed less reliably than the panel overall.
- **SWE-agent** (arXiv:2405.15793, Yang et al., v3, 11 Nov 2024):
  **full text reviewed**. On SWE-bench Lite, GPT-4 Turbo with SWE-agent
  resolved more issues than the same model with the shell-only interface.

All eight papers in the issue #64 inventory have full-text reviews. The three
additional papers requested by the Gravitas 5.0 brief are reviewed separately
below.

### Full-text reviews

#### Harness-Bench v2 — Yao et al., 15 Oct 2026

Source: [arXiv:2605.27922 v2, full text](https://arxiv.org/html/2605.27922v2).

**Research question.** How much do harnesses change the work a fixed model can
deliver, and how do quality, completion standards, and execution cost trade
off?

**Setup.** The paper builds 300 sandboxed tasks across six work categories and
17 subcategories, with 1,408 scored modules and final-artifact/workspace
oracles. It compares seven harnesses using ten language-model backends on
general tasks and seven on multimodal tasks. Runs use a 200K input-context
threshold and 150-turn cap. Each task/model/harness combination is evaluated
once; 6,864 sampled runs are used for trajectory-error analysis.

**Findings.** Harness rankings vary by model and by whether the target is mean
quality, threshold completion, or full credit. General-task score gaps range
from 5.0–9.5 points for nine models and reach 39.2 points for Qwen. Verification
and state/artifact errors are common. Most sampled tool errors are followed by
recovery, but the next action must actually change; coherent outputs can still
omit required evidence.

**Limitations and confounders.** A single run per configuration cannot
estimate run-to-run variance. Results cover selected everyday workflows and
specific model/harness versions. They do not establish a universal harness
ranking or a coding-agent effect for Gravitas.

**Gravitas equivalent and cost.** Gravitas has contract-bound criteria,
validators, and a licensed repository fixture, but not this cross-harness,
paired delivery study. The paper's evaluation spans thousands of model runs
and requires task-oracle construction and human trajectory review; its
single-run design reflects that cost. No comparable Gravitas API budget or
outcome has been collected.

**Falsifiable experiment.** On a licensed repository task set, compare a fixed
baseline and candidate harness under the same independent artifact validator
and per-run budget. Pre-register repeated paired runs, score each required
artifact module plus full completion, and report cost beside quality. If the
candidate does not improve held-out delivery after accounting for run
variance, reject it. This remains blocked on a declared model budget and
independent evaluator custody (#66).

**Build/drop verdict.** Adopt artifact-level scoring and quality/cost reporting
as evaluation design. Do not copy the 300-task suite or transfer its results to
Gravitas; keep comparative claims blocked until the paired experiment exists.

#### AHE v5 — Lin et al., 22 Nov 2026

Source: [arXiv:2604.25850 v5, full text](https://arxiv.org/html/2604.25850v5).

**Research question.** Can a coding harness be improved through an observable
loop that exposes editable components, rollout evidence, and predictions about
the effects of each edit?

**Setup.** AHE separates the harness into prompt, tools, middleware, and
long-term memory. A code agent, debugger, and evolve agent share GPT-5.4 at
high reasoning. One ten-iteration campaign on 89 Terminal-Bench 2 tasks took
about 32 hours; the frozen result was also tested on SWE-bench Verified and
five alternate model/reasoning settings.

**Findings.** Pass@1 increased from 69.7% to 77.0% in the reported campaign.
Component ablations locate gains in tools, middleware, and memory rather than
the system prompt. The model's regression predictions were weak: 11.8%
precision and 11.1% recall, only about twice the random baselines. The authors
report that justified edits still caused mostly unforeseen regressions.

**Limitations and confounders.** The result comes from one high-variance
evolution campaign. The step budget and timeouts were fitted to GPT-5.4 high;
cross-model results therefore mix portability with operating-point effects.
Repository-scale deployments and human-in-the-loop workflows remain untested.
The authors characterize the system as a research prototype without a complete
guardrail stack.

**Gravitas equivalent and cost.** Gravitas has deterministic policy, versioned
contracts, validator evidence, and scaffold metrics, but no autonomous
self-modification loop. AHE's single campaign took about 32 hours with three
model-driven roles plus transfer runs; its cost is high and is not a budget
that can be assumed for Gravitas.

**Falsifiable experiment.** For any future offline optimizer, record predicted
affected tasks and regression risks before each edit; evaluate every candidate
on a fixed task panel with independent validators. Measure prediction
precision/recall and paired outcomes across multiple runs. Reject the loop if
regression detection stays near chance or improvements disappear on held-out
tasks.

**Build/drop verdict.** Keep the human promotion gate and falsifiable edit
records proposed for #69. Do not add autonomous harness mutation to the
runtime before an independent holdout, regression checks, and a declared
budget exist.

#### Meta-Harness v1 — Lee et al., 30 Mar 2026

Source: [arXiv:2603.28052 v1, full text](https://arxiv.org/html/2603.28052v1).

**Research question.** Does searching over executable harness code benefit
from letting an agent inspect prior candidates' source, scores, and raw
execution traces rather than only aggregate feedback or summaries?

**Setup.** The proposer is Claude Code with Opus 4.6. The paper evaluates
online text classification, mathematical reasoning, and Terminal-Bench 2.
For coding, it searches and performs final evaluation on the same 89-task
benchmark, with manual inspection and regex audits for task-specific leakage.
Text-classification comparisons use held-out test sets.

**Findings.** On text classification, the selected harness beats ACE by 7.7
points while using 11.4K context tokens versus ACE's 50.8K. In the trace
ablation, full trace access reaches 50.0 median and 56.7 best accuracy,
compared with 34.6/41.3 for scores only and 34.9/38.7 for scores plus
summaries. On Terminal-Bench 2, the reported pass rates are 76.4% for Opus 4.6
and 37.6% for Haiku 4.5.

**Limitations and confounders.** The coding search and final score use the
same benchmark; manual and regex leakage checks do not replace an independent
holdout. The proposer study uses one coding-agent family, and the paper notes
that broader proposer comparisons remain future work. The measured text and
coding results are not evidence of a Gravitas gain.

**Gravitas equivalent and cost.** Gravitas already preserves hash-linked
session and validator evidence, but it has no queryable harness-search loop.
Meta-Harness requires a capable Opus 4.6 proposer and repeated candidate
evaluations; the paper describes searches taking hours. Exact transferable
API spend is not established here.

**Falsifiable experiment.** If #69 is revisited, compare trace access with
scores-only and summary-only feedback on disjoint licensed search and holdout
tasks. Keep the proposer, candidate count, and cost budget fixed; score the
holdout with independent validators and repeat paired runs. Drop trace-driven
search if it fails to improve held-out delivery per token/API cost.

**Build/drop verdict.** Retain full local traces as evidence and as a possible
future retrieval source. Defer the optimizer until holdout separation,
candidate limits, human promotion, and budget controls are enforceable.

#### SWE-agent v3 — Yang et al., 11 Nov 2024

Source: [arXiv:2405.15793 v3, sections 4–5 and Appendix E.3](https://arxiv.org/html/2405.15793v3).

**Research question.** Does an interface designed for a coding agent help
it resolve issues compared with a standard shell?

**Setup.** The authors compare a custom search, view, and edit interface with
non-interactive retrieval and an interactive shell. The headline Lite
comparison uses GPT-4 Turbo on 300 issues. Each run has a USD 4 cap.

**Findings.** The custom interface resolved 18.0% of Lite issues versus
11.0% for shell-only. In a separate edit-tool ablation, the interface with
lint feedback resolved 18.0%, compared with 15.0% without that feedback.

**Limitations and confounders.** The lint ablation covers one model and
benchmark split. The interface was tuned on development examples, and the
shell comparison changes several features at once. Neither comparison
shows that Gravitas needs its own editor.

**Gravitas equivalent and cost.** Gravitas already has repository-aware
validators and a reproduction workflow (see [ADR-0006](../adr/0006-verification.md)).
A structured hint can reuse validator output without a new model call,
but adds prompt tokens; testing it live still takes paired runs.

**Falsifiable experiment.** On pinned, licensed syntax-repair tasks, compare
raw validator output with the same output plus one next-action hint. Keep
model, host, validator, and budget fixed. Count repeated invalid edits and
final validator passes. Drop the hint if it does not reduce repeated
invalid edits or if it lowers the pass rate.

**Build/drop verdict.** Test the hint under #61 before changing the default
workflow. Do not build a new editor from this evidence.

#### Harness-IF v1 — Huang et al., 12 Aug 2026

Source: [arXiv:2608.11727 v1, sections 3–5](https://arxiv.org/pdf/2608.11727v1).

**Research question.** How reliably do coding agents follow instructions
that conflict with their usual behavior, and does the instruction surface
affect compliance?

**Setup.** The main experiment uses 60 multi-turn coding tasks, 256 rules
that received verdicts, and 12 model builds. It compares aggregate accuracy
with accuracy on rules that differ from each build's measured default.

**Findings.** Every build scored lower on that subset; the mean gap was
5.81 percentage points. The direction survived common-support and
deterministic-only checks. This supports tracking specific rule violations
rather than inferring compliance from an overall score.

**Limitations and confounders.** An LLM judge was involved in 86.8% of
verdict rows, and a judge swap changed individual labels. Adjacent model
rankings were not resolved. The separate deterministic pilot uses four
synthetic conflict pairs; it does not establish universal precedence
across hosts.

**Gravitas equivalent and cost.** Required validators and the completion
gate already check explicit criteria. Begin with a local deterministic
fixture; a live comparison would add paired model runs and fixture upkeep.

**Falsifiable experiment.** Use a harmless documentation task with an
explicit output requirement. Compare prose-only instructions with the same
instructions backed by an existing validator. First check labeled passing and failing fixtures for misses and false
rejections. If that works, compare omissions and false rejections in paired
runs with the same model, host, and budget. Drop the check if it does not
reduce omissions without introducing false rejections.

**Build/drop verdict.** Keep narrow executable checks for observable
requirements. Do not build a general instruction-precedence layer or add
model rankings from this paper.

#### Adaptive Auto-Harness v2 — Liu et al., 3 Jun 2026

Authors: Zewen Liu, Zhan Shi, Yisi Sang, Bing He, Minhua Lin, Tianxin Wei,
Dakuo Wang, Benoit Dumoulin, Wei Jin, and Hanqing Lu.

Source: [arXiv:2606.01770 v2, full text](https://arxiv.org/html/2606.01770v2).

**Research question.** Can an agent harness keep improving over open-ended,
changing task streams, and can a tree of specialized harnesses route each new
task to a suitable branch?

**Setup.** The study uses PolyBench prediction markets (5,075 tasks),
CTF-Dojo security challenges (261), and FutureX event forecasts (503).
Its full system uses Sonnet 4.6 for solving and routing and Opus 4.6 for
evolution, at temperature 0; solver calls allow up to 80 turns. The paper
compares a stateful four-role evolver, solve-time routing, and a human-steering
channel. Metrics differ by stream: accuracy/return for PolyBench and Pass@1
for the other two.

**Findings.** The full system reports 80.9% PolyBench accuracy, +330% return,
50.2% CTF-Dojo Pass@1, and 47.3% FutureX Pass@1; the best variant differs by
metric and stream. In the multi-agent ablation, the full system improves over
the single-agent evolver from 20.3 to 44.3 CWR on PolyBench, 38% to 43% on
CTF-Dojo, and 38% to 44% on FutureX. Removing cross-cycle memory causes the
broadest degradation. The routing analysis finds weaker results on FutureX,
where source acquisition is the bottleneck.

**Limitations and confounders.** The three streams are prediction, security,
and forecasting tasks, not software-engineering tasks. The paper describes
evolution and adaptation losses as analytical quantities rather than directly
measured oracle losses. Results are tied to its model versions, task streams,
and metric definitions; the paper does not report a comparable exact API
invoice. They do not establish that harness evolution or routing improves
Gravitas.

**Gravitas equivalent and cost.** Gravitas has a deterministic context scout
and direct/compact/deep/replan decisions, but it does not evolve harness code
or route tasks through a learned harness tree. The reported full-system runs alone contain 5,839 solver trajectories;
running the evolver and router adds model calls. The paper does not provide
an exact API invoice or transferable USD cost for reproducing them.

**Falsifiable experiment.** On a licensed, held-out coding-task set, compare
the existing fixed workflow with a deterministic task-family route. Hold the
model, task, and token budget constant; report paired validator pass rates and
tokens per task across repeated runs. Drop the route if it fails to improve
held-out completion per token or if family routing regresses any declared
critical category.

**Build/drop verdict.** Keep the existing deterministic planner and scout.
Do not add self-modifying harness evolution from evidence gathered on
non-coding streams; test only a small, deterministic routing candidate if an
independent held-out experiment supports it.

#### Harness Engineering source-code study v1 — Barbaste et al., 15 Jul 2026

Authors: Paul Barbaste, Tristan Darrigol, Germain Vu, and Tom Wiltberger.

Source: [arXiv:2609.00006 v1, full text](https://arxiv.org/html/2609.00006v1).

**Research question.** What design patterns appear in current coding-agent
harnesses, and which architectural choices recur across implementations?

**Setup.** The authors inspect source snapshots pinned to July 2026 for 11
systems (10 coding-agent harnesses and OpenClaw as a gateway contrast), with
Omnigent as a meta-harness contrast. The corpus covers roughly four million
lines across Python, TypeScript, and Rust. The paper organizes its source
analysis around seven subsystems and catalogs 29 patterns. Claude Code is
analyzed from a March 2026 source snapshot; its July binary is not treated as
equivalent source evidence.

**Findings.** The audit reports no general-purpose agentic framework imports
in the 11-system corpus and no vector-embedding retrieval over code. The
systems instead use deterministic tools such as ripgrep, syntax-aware
parsers, globbing, and discovered Markdown context. The paper reports 13
cross-cutting observations and does not benchmark or rank the systems.

**Limitations and confounders.** This is source reading, not runtime
measurement; architectural comparisons involve qualitative judgment, and
reported benchmark figures are taken from system documentation. The systems
are changing quickly, one vendor source surface is an unofficial snapshot,
and the findings describe this pinned corpus rather than proving that
frameworks or embeddings never help.

**Gravitas equivalent and cost.** Gravitas already uses a deterministic
repository index, context scout, and portable skills. It has no code-vector
retrieval or general-purpose agent-framework dependency. The study uses
source access and manual analysis; it reports no runtime experiment or model
API cost.

**Falsifiable experiment.** On licensed repositories with held-out bug-fix
tasks, compare the existing deterministic scout with a vector-retrieval
candidate at the same context-token budget. Measure top-k relevant-file
recall, independent validator pass rate, index size, and retrieval latency.
Keep the candidate only if it produces a repeatable held-out improvement that
justifies its indexing, operational, and privacy costs.

**Build/drop verdict.** Retain deterministic retrieval as the default and do
not add a generic agent framework or code embeddings on the strength of a
source inventory alone. Revisit only after the stated equal-budget experiment
shows a material benefit.

#### The Scaffold Effect v1 — Vats & Golev, 8 Jun 2026

Authors: Naman Vats and Oleg Golev.

Source: [arXiv:2607.22585 v1, full text](https://arxiv.org/html/2607.22585v1).

**Research question.** When the model and tasks are held fixed, how much do
coding-agent harnesses change delivery quality, token use, and human oversight?

**Setup.** The study runs three harnesses (Goose, OpenCode, and
OpenHands-SDK) with two models (Qwen 3.6 Plus and MiniMax M2.5) across 50
stratified tasks drawn from the public 200-task Terminal-Bench Pro set: 300
trials total. Each task has deterministic pytest evaluation; pass-rate
comparisons use paired-task bootstrap intervals.

**Findings.** Paired pass-rate differences range from 0 to 8 percentage
points, with intervals including zero for all but the largest pairwise gap.
Token cost per solved task varies much more: OpenCode uses 40.8 times
Goose tokens with Qwen and 41.9 times with MiniMax. The study also reports
harness-specific failure fingerprints and no-action turns, arguing that
pass-rate-only model comparisons omit operational costs.

**Limitations and confounders.** Fifty tasks make each task worth 2 percentage
points, so the pass-rate results are descriptive. Goose token totals lack an
input/output split; Goose and OpenHands-SDK use 40-turn caps while OpenCode
uses a wall-time cap, and a “turn” may represent different numbers of model
calls. The study covers only three harnesses and two models, and provider
defaults can change.

**Gravitas equivalent and cost.** Gravitas instruments solved-token cost,
time to first validator PASS, and episode-level failure fingerprints, but
does not have this paired multi-harness comparison. The paper reports token
counts rather than a transferable USD bill. A Gravitas replication would
require 300 or more controlled model runs and an independently maintained
task evaluator; no paid runs are included here.

**Falsifiable experiment.** If a model budget is authorized, run the same
licensed tasks through pinned Gravitas and reference harness configurations
with identical model routes, turn/token limits, and independent evaluators.
Repeat paired runs and report pass rate, tokens per solved task, latency, and
no-action turns. Reject any cost-efficiency claim whose paired intervals do
not support it.

**Build/drop verdict.** Keep the existing cost and failure metrics, but do
not transfer the paper's token ratios or pass rates to Gravitas. Defer live
comparison until a model budget, pinned provider routes, and independent
evaluation are available.


Issue #64's paper inventory is 8/8 full-text reviewed. The Gravitas 5.0 brief's
three additional named papers are reviewed below, for 11 distinct papers
across both lists. Further unread research topics include the scaling agentic
verifier (PMLR v306), tool-augmented reasoning, search-based repair,
test-time compute allocation, differential/metamorphic testing, hierarchical
retrieval, memory compression, planning under uncertainty, model-router
economics, prompt injection versus agents, and multi-agent versus single-agent
empirical work.

### Additional sources outside the eight-paper count

- **OpenAI**, [official SWE-bench Verified review](https://openai.com/index/why-we-no-longer-evaluate-swe-bench-verified/) (Feb 2026): the prior audit records that 59.4% of audited tasks were flawed and notes verbatim gold-patch recall as a contamination risk. This informs the oracle audit in #66.
- **Agentless** ([official repository](https://github.com/OpenAutoCoder/Agentless)):
  The full-text paper review appears below. The separate pinned source review
  records its localize/repair/validate pipeline and hierarchical fault
  localization. The paper's historical SWE-bench cost is not treated as a
  current price or a Gravitas result.

### Issue #72 teardown progress

The completed reports are pinned source reviews, not executed comparisons:

- [Agentless](competitor-teardown-2026-12-05.md), commit
  `5ce5888b9f149beaace393957a55ea8ee46c9f71`.
- [SWE-agent](competitor-teardown-swe-agent-2026-12-05.md), commit
  `3ea751c087f32b16e039a2233dd6eefecef325d5`.
- [Aider](competitor-teardown-aider-2026-12-05.md), commit
  `5dc9490bb35f9729ef2c95d00a19ccd30c26339c`.
- [OpenCode](competitor-teardown-opencode-2026-12-05.md), commit
  `5b2875caf8c39163786e06fdcbad434b052fed55`.

All four requested source slices are complete. No system-wide ranking or
runtime advantage is claimed; comparable experiments remain unrun.

### Additional full-text reviews named by the Gravitas 5.0 brief

These reviews supplement the eight-paper issue #64 inventory. They use the
full source and keep each paper's benchmark results separate from Gravitas
findings.

#### ReAct — Yao et al., arXiv v1 (6 Oct 2022)

Source: [arXiv:2210.03629 v1, full text](https://arxiv.org/html/2210.03629v1).

**Research question.** Does interleaving language-model reasoning with task
actions and environment observations improve language reasoning and interactive
decision-making compared with reasoning-only or action-only prompting?

**Method.** The paper evaluates prompting on HotpotQA, FEVER, ALFWorld, and
WebShop, with separate fine-tuning experiments on HotpotQA. The knowledge
tasks use an external Wikipedia interface; the interactive tasks return
environment observations after each action. Its PaLM-540B prompting results
compare ReAct with chain-of-thought (CoT), action-only, and combined prompting
variants. ALFWorld evaluates on 134 unseen games; WebShop uses 500 test
instructions.

**Findings.** On PaLM-540B, ReAct scores 27.4 exact match on HotpotQA and
60.9 accuracy on FEVER, versus CoT's 29.4 and 56.3. Combining self-consistent
CoT with ReAct reaches 34.2 and 64.6 respectively. In ALFWorld, the best of
six ReAct prompts reaches 71% success versus 45% for action-only prompting.
On WebShop, ReAct reaches 40.0% success versus 30.1% for action-only.

**Limitations.** These are language and simulated-environment tasks, not
repository repair. ReAct trails CoT on HotpotQA in the single-prompt result.
In a human-labelled sample of failure cases, 23% of ReAct's HotpotQA errors
were attributed to uninformative search results, and repetitive thought/action
loops were also observed. The findings depend on prompt design, model, and
environment quality.

**Gravitas applicability and proposed mechanism.** The paper supports tying
reasoning to observed tool outcomes, while its errors show that an observation
does not guarantee a correct next step. Keep tool results and validator runs
as evidence records; model-generated reasoning remains a plan or explanation,
not proof that an action succeeded. This reinforces the existing policy and
fresh-evidence boundary rather than motivating mandatory deep planning.

**Falsifiable experiment.** First use offline event fixtures to assert that a
missing, failed, or malformed tool result cannot be credited as completed
work, and that a repeated action/result loop is surfaced. A model comparison
would need pinned tasks, independent validators, and a declared inference
budget; no such runs are included here.

**Build/drop verdict.** Keep action/observation provenance auditable, and add
loop diagnostics only where the host ledger exposes repeated outcomes. Do not
import ReAct's success rates or treat its reasoning traces as completion
evidence.

#### Plan-and-Solve Prompting — Wang et al., ACL 2023

Source: [ACL 2023 paper, full text](https://aclanthology.org/2023.acl-long.147.pdf).
Published in July 2023.

**Research question.** Can a zero-shot plan-then-solve prompt reduce missing
steps in multi-step reasoning, and can more explicit calculation instructions
also reduce arithmetic errors?

**Method.** Plan-and-Solve (PS) asks the model to decompose a task before
solving its subtasks. PS+ adds instructions to identify relevant quantities,
intermediate results, and calculations. The authors evaluate ten datasets:
six arithmetic, two commonsense, and two symbolic reasoning tasks. Main
zero-shot comparisons use GPT-3 text-davinci-003 with greedy decoding
(temperature 0); few-shot baselines use separate demonstrations.

**Findings.** Across six arithmetic datasets, PS+ averages 76.7% accuracy
versus 70.4% for zero-shot CoT, a 6.3 percentage-point difference. PS+ is
slightly below the paper's 77.6% manual-CoT average, and it does not remove
all errors. The paper also reports improvements over zero-shot CoT on both
commonsense datasets and on the Last Letter symbolic task.

**Limitations.** The experiments concern general reasoning, not software
engineering tasks or repository changes. The authors report prompt sensitivity
and say semantic misunderstanding errors remain. The arithmetic aggregate is
specific to the evaluated GPT-3 model and six datasets; it does not establish
that a plan-first prompt improves current coding agents.

**Gravitas applicability and proposed mechanism.** Explicit decomposition is
useful for tasks whose dependencies warrant it, but the paper does not justify
requiring a plan for every change. Keep adaptive planning tiers. For deep
planning, expose steps and acceptance criteria separately, then let owned
validators determine whether the implementation satisfies them.

**Falsifiable experiment.** On a fixed task set, compare direct, compact, and
deep planning with a rubric that counts missed acceptance criteria, rework,
and added steps. Any model-based comparison must pin model and prompt versions,
use independent task validators, and declare its inference budget in advance.

**Build/drop verdict.** Retain optional decomposition for complex work. Do not
claim PS+ improves Gravitas or make planning depth universal.

#### Agentless — Xia et al., arXiv v2 (29 Oct 2024)

Source: [arXiv:2407.01489 v2, full text](https://arxiv.org/pdf/2407.01489).
The paper was first submitted on 1 July 2024; this review uses v2.

**Research question.** Can a bounded, staged pipeline solve repository issues
without giving a language model an autonomous tool-use loop?

**Method.** Agentless separates issue resolution into hierarchical
localization, repair, and patch validation. It locates candidate files,
program elements, and edit locations; samples multiple patch candidates; then
uses existing regression tests and generated reproduction tests to filter and
select a patch. Its main SWE-bench Lite evaluation covers 300 issues. The
paper also reports a separate SWE-bench Verified result and ablates candidate
sampling and test-based selection.

**Findings.** The authors report 96 correct fixes on SWE-bench Lite (32.0%)
and a $0.70 cost for their evaluated setup. Their ablation reports 77 fixes
with majority selection, 81 after adding regression-test filtering, and 96
after adding generated reproduction-test filtering. On SWE-bench Verified,
they report 194 of 500 issues resolved (38.8%). These are results from the
paper's 2024 model and evaluation setup, not Gravitas measurements or current
prices.

**Limitations.** The paper notes possible overlap between GPT-4o training data
and SWE-bench patches, and cautions that results on one benchmark may not
generalize. Its analysis found exact ground-truth patches in 4.3% of Lite
issue descriptions, insufficient information in 10.0%, and misleading
solutions in 5.0%. Its baselines span different tools and published evaluation
setups, so aggregate rankings are not a controlled comparison with Gravitas.

**Gravitas applicability and proposed mechanism.** Candidate generation and
test-based selection are useful comparison points for bounded repair. Keep
generated reproduction tests tagged as candidate-selection evidence, not as
owned acceptance validators. Where a trusted fix exists, check that the
reproduction test fails on the baseline and passes on that fix. Preserve
candidate artifacts and select against declared, independent criteria.

**Falsifiable experiment.** On pinned, licensed repository tasks, compare a
fixed candidate tournament with and without generated reproduction tests.
Keep model route, candidate budget, regression suite, and independent evaluator
constant; report selection accuracy, false acceptance, and inference cost.
No paid model run or comparative result is included in this review.

**Build/drop verdict.** Use Agentless as a simple staged baseline. Retain
independent validation and bounded candidate selection; do not copy its
reported solve rate or cost into Gravitas claims.

## 3. System implementation audit (focused source sample, 2026-12-01)

The pins below identify the exact repository snapshots read. Findings describe
those source surfaces; README claims are attributed to the project, not treated
as independently measured facts. The earlier [project review](../project-review-2026-11-03.md)
contains the prior SWE-agent, Agentless, Aider, and OpenCode inspection notes.

### Solver runtimes and repository tools

- **SWE-agent** — commit [`3ea751c`](https://github.com/SWE-agent/SWE-agent/tree/3ea751c087f32b16e039a2233dd6eefecef325d5).
  The pinned agent source has configured message templates, action sampling,
  history processing, retry loops, model limits, and trajectory records; the
  prior review also read its tool configuration. This supports testing the
  action/observation interface as a runtime mechanism, not claiming that any
  one interface wins. The system was not executed here. The focused,
  mechanism-by-mechanism comparison for issue #72 is in the
  [SWE-agent teardown](competitor-teardown-swe-agent-2026-12-05.md).
- **Mini-SWE-Agent** — commit [`04d809c`](https://github.com/SWE-agent/mini-swe-agent/tree/04d809ceab9df28f9adaed044884180159172930).
  Its pinned `DefaultAgent` keeps a message list, loops through step/query/action,
  applies configurable step, cost, wall-time, and consecutive-format-error
  limits, and saves the trajectory in `finally`. The README describes a
  bash-only, linear-history baseline. Its cost and simplicity claims were not
  reproduced. This is a useful minimal baseline for GravitasBench.
- **Agentless** — commit [`5ce5888`](https://github.com/OpenAutoCoder/Agentless/tree/5ce5888b9f149beaace393957a55ea8ee46c9f71).
  The earlier source review inspected localization, repair, and reranking
  stages. It is a staged repository-repair baseline against which to test
  whether Gravitas's extra planning and evidence work reduces false completion
  enough to justify its runtime cost; no comparison was run.
- **Aider** — commit [`5dc9490`](https://github.com/Aider-AI/aider/tree/5dc9490bb35f9729ef2c95d00a19ccd30c26339c).
  Its pinned `RepoMap` implementation has a configurable token cap, syntax-tag
  context, and a persistent tag cache. A falsifiable follow-up is to compare
  file-localization recall per context token against a no-map baseline on
  licensed tasks. No recall or speed advantage is claimed. The focused
  issue #72 source comparison is in the [Aider teardown](competitor-teardown-aider-2026-12-05.md);
  Aider was not run, and no runtime advantage is claimed.

### Host runtimes and permission surfaces

- **OpenHands** — commit [`9aa6c2c`](https://github.com/OpenHands/OpenHands/tree/9aa6c2c3643b27ba617797cef9a51527dcef4330).
  The inspected Agent Canvas architecture describes a frontend talking to an
  Agent Server, optional automation and hosted services, and distinct local,
  mock, and packaged modes. It warns that local operation can expose the host
  workspace and points to Docker sandboxing. This is a UI/runtime-boundary
  source, not a full audit of the Agent Server execution loop.
- **OpenCode** — commit [`43a85e8`](https://github.com/anomalyco/opencode/tree/43a85e81ee284745b61c3866439eff722b2dd673).
  The pinned permission policy implements ordered last-match rule layers and a
  separate fallback for saved approvals; fallback does not replace explicit
  `allow` or `deny`. The existing Gravitas adapter still needs payload and
  live-version validation; OpenCode's own policy design does not establish
  Gravitas host parity.
- **Gemini CLI** — commit [`60f8082`](https://github.com/google-gemini/gemini-cli/tree/60f8082b14ffa7f10b608270232f3f57b5abbec8).
  Its checkpointing documentation describes a shadow Git snapshot plus
  conversation/tool-call history before file changes, with `/restore`; the
  setting is disabled by default. This suggests a recovery test for interrupted
  edits, but checkpointing does not itself prove a task or validator passed.
  The pinned README also records a product and account-scope transition, so
  results from older Gemini CLI configurations should not be generalized to
  the current CLI.
- **Codex** — commit [`51957a2`](https://github.com/openai/codex/tree/51957a2da59d330260046b92d5bed01b5a42d7b1).
  The inspected change serializes multiple declined command approvals before
  publishing a stopped turn and adds a regression test. The broader local
  harness/permission model is documented in the [Codex platform architecture](https://developers.openai.com/blog/codex-as-a-platform)
  and [sandbox guidance](https://developers.openai.com/api/docs/guides/agents-api/environments/security);
  the Agents API describes a managed harness and must not be conflated with
  the local CLI. No Codex or Gravitas comparative outcome was measured.
- **Claude Code** — official [agent-loop](https://code.claude.com/docs/en/how-claude-code-works),
  [permissions](https://code.claude.com/docs/en/permissions), [hooks](https://code.claude.com/docs/en/hooks),
  and [subagent](https://code.claude.com/docs/en/sub-agents) documentation,
  accessed 2026-12-01. The docs describe a gather-context/action/verify loop,
  configurable permission rules, lifecycle hooks, and subagents with separate
  context and permissions. Anthropic does not publish the Claude Code runtime
  source here, so this is a dated public-interface review, not source-code
  inspection.

### Workflow and portable instructions

- **Superpowers** — README at commit [`22f0b46`](https://github.com/obra/superpowers/tree/22f0b463e7a5e579904dd6211a520321035526f7),
  release v7.0.2. It describes an opt-in-by-installed-skills workflow from
  brainstorming and worktree setup through planning, TDD, review, and branch
  finishing. This is a workflow convention carried through skills; it is not
  evidence that every host mechanically enforces each step.
- **Agent Skills** — the authoritative `docs/specification.mdx` at commit
  [`83021e2`](https://github.com/agentskills/agentskills/blob/83021e2be457a9b6679148719c1f6074f0ad975e/docs/specification.mdx).
  It defines the portable `SKILL.md` directory/frontmatter format and describes
  progressive disclosure. `allowed-tools` is experimental and support may
  vary; format conformance does not imply permission enforcement.

### Implementation decisions and falsifiable checks

| Observation from inspected sources | Decision for Gravitas | Falsifiable next check |
|---|---|---|
| Small linear loops and staged solvers provide simpler baselines than a large harness. | Keep mechanisms small and reuse existing modules. | Compare fixed, licensed tasks with and without the evidence gate; measure false completion, solve rate, and added calls. |
| Repository maps, task-specific context, and linear transcripts expose different context tradeoffs. | Keep context selection deterministic and auditable; do not add embeddings by default. | Measure localization recall per input token against a no-map baseline. |
| Host permission models differ in ordering, event payloads, and recovery behavior. | Keep adapters version-aware and test explicit deny, ask, allow, missing-result, and interruption cases. | Run pinned fixtures for every supported host version before any compatibility claim. |
| Checkpoints preserve file snapshots and some conversation/tool state, while validator evidence serves a different purpose. | Treat restore state and proof-of-completion as separate records. | Interrupt before and after a validator, restore files, then assert that stale evidence cannot pass. |
| Workflow skills and portable skill specifications express process and metadata, not guaranteed enforcement. | Keep mandatory invariants in deterministic policy and validators. | Inject conflicting skill instructions and confirm configured policy still governs a tool action. |

These checks are proposals, not completed experiments. No performance result
from another project is attributed to Gravitas.

## 4. Developer-report corpus (35/30 collected)

The developer-report corpus (#73) is complete: 35 public reports from five
repositories are deduplicated and organized into six failure classes. Three
entries link local synthetic analogues to existing tests; they do not claim
that the upstream products were reproduced. The [dated developer-report corpus](developer-reports-2026-12-05.md) records source
links, observed symptoms, trigger context, labels, and evidence boundaries.
The collection is qualitative and is not a prevalence estimate.

## 5. What NOT to build (standing)

- Vector-DB / embedding retrieval as a default dependency (privacy, cost).
- Agent swarms without measured benefit per task family.
- Mandatory planning ceremony for trivial tasks.
- Self-modifying harness without human promotion gate.
- New overlapping frameworks where a scoped fix to an existing module suffices.
