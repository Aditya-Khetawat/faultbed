# Ideas (not in v0.1)

Ideas outside the [design goals](design-goals.md) land here instead of in the code.

- **Adversarial scheduling mode.** An opt-in mode that reorders ready callbacks, clearly labelled, with every finding re-checked under FIFO before it is reported. See ADR-0001 for why this is off by default.
- **Track finished tasks instead of scanning for them.** `SimEventLoop._record_finished_tasks` checks every live task after each step ([limitations.md](limitations.md#performance)). A faster version would collect only the tasks that stepped, plus eagerly started and garbage-collected ones, and must record `task.finish` in exactly the order the scan does, or saved artifacts stop replaying.
- **TypeScript port.** A non-goal for now.
