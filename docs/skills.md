# Skills

A skill is a short procedure an agent loads when a task needs it. devloop ships the
skills below; `devloop sync` renders each one named in `skills.include` (all of them by
default) into every folder in `agents.skills_targets`, so each [supported
tool](tool-matrix.md) finds them. Each skill uses only portable frontmatter, names no
agent-specific tool, runs its commands through `devloop`, git and `gh`, and says when not
to use it. Tests enforce all of that.

| Skill | Use it to |
|---|---|
| `devloop-setup` | set up or repair the project's devloop layout |
| `session-start` | run `devloop status` first, and treat every part it could not read as unknown |
| `lessons-intake` | read the top review lessons, binding decisions and the branch's hand-off notes before changing code |
| `pr-workflow` | take one change from a fresh branch to a merged pull request |
| `split-stack` | plan a change over the size limit as a stack of small PRs |
| `stateful-change` | write states, identities and invariants, then the end-state test, then the code |
| `validate-model-change` | choose independent model evidence, exercise freshness and boundaries, and check saved results and release claims |
| `review-locally` | run the model reviewers on the branch before pushing |
| `address-review` | work through one review round and push once |
| `decision-record` | record an owner's decision in `docs/decisions/` |
| `testing-and-ci` | write tests that can fail and CI that fails closed |
| `python-package` | scaffold a typed package and prove it from its wheel |
| `release` | bump the version, build the changelog, tag and publish |
| `council-design` | draft and prove the project's council from the role library |
| `council-build` | design a tier-1 or tier-2 change with the council's roles before writing it |
| `council-review` | review a change as the council, every serious finding proven |

A project's own skills go in `<skills.project>/<name>/SKILL.md` (`devloop/skills` by
default) and are rendered the same way. A project skill may not share a name with a
shipped one. Never install a community skill unreviewed: malicious skills have been found
in public registries.
