# Validators (solver-blind metadata)

The eight existing HARV files are **draft metadata**, not executable
validators. Their `criteria_sha256` values cover the task ID and public
criteria, not hidden tests. `hidden_validator_status: not_provided` means
there is no validator artifact bound to that draft.

The harvester can accept `--hidden-validator` pointing to a file outside the
source checkout and record the SHA-256 of its actual bytes, without copying
the source into the draft. A recorded digest alone does not demonstrate
private custody, execution, license compatibility, or reproducibility. The
implementation runner currently uses synthetic fixtures; it does not execute
the harvested repositories or these validator files. Do not paste hidden test
source into this directory.
