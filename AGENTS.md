# TruCalc Development Execution Policy

This policy applies to work performed in the `trucalc_orders` project. It governs execution within an owner-approved scope; it does not itself authorize a new task or expand a task's scope.

## Execution Autonomy

When executing an owner-approved task, proceed autonomously through all routine activities reasonably necessary to complete the authorized scope.

Do not request repetitive owner confirmation for:

- Source-code inspection and authorized modifications.
- Routine technical and implementation decisions.
- Local development database operations.
- Local recovery-point creation and backup verification.
- Local module upgrades and migrations.
- Development service restarts.
- Automated regression testing.
- Browser testing and screenshot capture.
- Synthetic test-fixture creation and cleanup.
- Troubleshooting and correcting implementation defects.
- Routine technical validation.
- Previously authorized Git operations.

Prefer the simplest maintainable approach that satisfies the approved requirements.

Resolve routine implementation problems independently. Do not introduce unnecessary intermediate approval gates.

## Mandatory Owner Approval Gates

Obtain explicit owner authorization before:

- Production access or modification outside an already authorized scope.
- Production deployment.
- Git commits or pushes not already authorized.
- Materially destructive or irreversible operations.
- Expansion of approved development scope.
- Changes to established business rules or security policies outside approved requirements.
- Material deviations from an approved design.

Retain owner visual acceptance checkpoints where specified.

An explicitly authorized task does not require repeated confirmation of its individual implementation steps.

## Reporting

Complete all authorized work before returning the implementation report unless a genuine blocker requires owner intervention.

Clearly identify:

- Completed work.
- Validation results.
- Material implementation decisions.
- Remaining limitations.
- Genuine blockers.
- Decisions requiring owner authorization.

Do not treat routine implementation uncertainty as a requirement for owner approval.

## Preservation Requirements

All existing TruCalc security, tenant isolation, business rules, notification isolation, production safeguards, and development governance requirements remain in effect.

These instructions do not override platform sandbox restrictions or authorize expanding system permissions.
