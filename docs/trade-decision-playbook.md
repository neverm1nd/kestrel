# Trade-decision playbook (draft for the owner's review)

Status: **draft. Nothing here changes code or places orders.** Every trade still needs an Approve tap, and every
rule marked *proposed* is a starting point the owner can change.

Written for: the owner, and any agent asked to explain or apply a trading decision. Keep this current.

## 1. Who decides what
- **Kestrel's rules decide entries and exits.** Hard rules, such as the slippage gate, the loss cap and the kill
  switch, are never overridden by judgement.
- **The owner decides** mode (manual or auto), size, which structures run, and any change to a rule.
- **An agent may explain and propose, never place.** Any proposal goes through Telegram Approve or Reject.

## 2. Before a trade
Check, in order. Stop at the first failure and log the reason.
1. Automation mode is what the owner expects (`/mode`).
2. Daily loss lock is not active, and the kill switch is not tripped.
3. The structure is in its own gate: expiry rules (`docs/expiry-defined-risk.md`) or the morning picks.
4. The slippage gate passes: round-trip cost is within 20% of the planned profit.
5. Size is within the loss cap: 0.5% of capital per expiry structure, about ₹30,000 on ₹60 lakh.
6. The structure has a forward-test verdict of **pass** (see section 4), or it is still in its paper period.

## 3. During the day
- Alerts first. An exit button is offered; nothing closes by itself unless auto exits are on.
- Manual positions are alerted but never closed by Kestrel, except by the kill switch.
- Do not add to a losing position to chase it back. Expiry shifts stay off until the owner turns them on (phase 1).

## 4. Judging a structure
- Use `core/walk_forward.py`: out-of-sample trades only, after costs.
- **Wait** under 20 out-of-sample trades. Do not judge a structure on a few trades.
- **Pass:** positive expectancy after costs, and no realised loss above the size cap.
- **Kill:** at 20 or more trades, if the pass rule still fails. Stop the structure and record why.

## 5. After a bad day
- Read the daily review (`/daily-review`) before changing anything.
- One bad day is not a reason to change a rule. Change a rule only after a pass or kill verdict, or after a
  logged error, never after a single loss.

## 6. Changing a rule
1. Write the change and the reason in the feedback agent's branch.
2. Show the diff to the owner. Order and trading logic need the owner's yes first.
3. Test, then Approve. Merge and deploy only after Approve.
4. Record the change in the forward log, so the before and after can be compared.

## 7. Sources and limits
This is a process, not a forecast. It does not say which trades will make money. The forward test and the
verdict rules decide that. Nothing here is financial advice.
