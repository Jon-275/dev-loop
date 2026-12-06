- **The test guard against hand-made shells sees more forms.** `tests/test_runner_shell.py`
  now catches a shell after a wrapper (`env -i`, `timeout 5`, `sandbox-exec -p ...`), before
  a flag, in a split string (`shlex.split("bash -eo pipefail -c ...")`), and from a bare
  import (`getoutput`, `system`); its docstring names the forms it still cannot see. The
  check that keeps a whole-file exemption from hiding a workflow harness now has its own test.
