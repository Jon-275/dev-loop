- **The merge gate can read `Base check`.** With `gate.base_check = true`, both lanes
  also need the pull request's own `Base check` to be a success recorded at the default
  branch's tip, with fewer than 1,000 of them on the head, and the base job (named once
  in `gate.checks`) to have passed with no run still going. Off by default; dev-loop
  turns it on, and its `base-trusted.yml` now names the pull request in its `run-name`
  and wakes the gate last (decision 0033). `Base check`'s "could not check" and "no
  record" texts now end with `[#<number> none …]`, so the gate reads them for their own
  pull request only.
