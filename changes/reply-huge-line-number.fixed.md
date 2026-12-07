- **A model reply Python cannot read fails the review instead of crashing it.** A reply
  with a number of over 4,300 digits (a finding's line, say) or nested about 10,000
  deep (on Python 3.12) made `json.loads` raise an error the review did not catch, so the run stopped
  with a traceback. It now fails the check with "<reviewer>'s reply is not JSON: a
  number too long" or "nested too deeply"; when an earlier part was already reviewed,
  that part is posted and the rest are listed as not reviewed, as for any failed part.
