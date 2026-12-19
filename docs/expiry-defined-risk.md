# Expiry-day defined-risk spec (draft for the owner's review)

Status: **draft. Nothing is live.** Numbers marked *proposed* are starting points for the owner to set. Every trade
still needs an Approve tap on Telegram. Nothing in this document places or closes an order by itself.

Written for: the owner, and the feedback agent when it changes expiry rules. Keep this current.

## 1. Principle
Strikes are chosen by **how far the market is expected to move**, not by a fixed percentage. A fixed 2% pays almost
nothing when volatility is low, and sits too close when it is high. Two measures are used, and the trade must pass both:
- **Delta:** the short strike's delta is between *proposed* 0.10 and 0.16.
- **Expected move:** the short strike sits at *proposed* 1.0 to 1.5 times the one-standard-deviation move to expiry,
  implied by India VIX and time left. The code can compute both: `scanner/position_risk.py` (delta) and
  `scanner/options_chain.py` (implied volatility).

## 2. What exists today
`scanner/expiry_engine.py` builds defined-risk structures (iron condor, bear call, bull put) with entry rules, a 50%
profit take, a stop and a 15:10 review. Its current short-strike rule is a minimum distance of 0.5% from spot, with
pinning and liquidity checks. It has no delta or expected-move selection, no shift rules, and exits are alerts only.

## 3. Entry
All hard rules must pass. One failure means no trade, and the reason is logged.
1. **Window:** 10:00 to 14:30 IST (existing).
2. **Strikes:** each short strike passes the delta band and the expected-move band in section 1.
3. **Structure:** iron condor by default. A single bear call or bull put only when the regime points one way.
4. **Minimum net credit:** *proposed* at least 15% of the widest wing, and at least *proposed* ₹5 a unit. Thin credit
   means the risk is not paid for, so skip the trade.
5. **Liquidity:** the existing open-interest and bid-ask limits on every leg.
6. **Slippage gate:** round-trip spread plus statutory charges within 20% of the planned profit
   (`max_spread.cost_pct_of_profit`). Expiry credits are small, so this will often block.
7. **Risk:** daily loss lock not active, no high-impact event today or tomorrow, one expiry structure open at a time.
8. **Size:** lots chosen so the maximum loss is a small share of the account. *Proposed:* no more than 0.5% of the
   ₹60 lakh account per structure (about ₹30,000), and no more than the existing 5,000-per-lot cap times lots.
   The cap is an owner decision (section 8).

## 4. Exits
- **Take profit early:** *proposed* 25% to 50% of the credit. Choose one; 50% is the current code.
- **Stop:** the lower of the credit or the loss cap (existing). An alert with an Exit button. No automatic exit unless
  the owner changes the mode and the exit setting.
- **Time exit:** close before the last-hour gamma spike, *proposed* by 14:45 IST, unless the owner decides to hold
  to expiry. This replaces the current 15:10 review as the default.
- **Hold to expiry:** only when at least 90% of the credit is captured and no short strike is within *proposed* 0.5% of
  spot. The owner decides.
- **Kill switch:** closes everything at the daily loss limit, in both modes, including manual option positions.

## 5. Adjustments (shifts)
Optional. Needs the owner's decision (section 8).
- **Trigger:** a short strike comes within *proposed* 0.5% of spot, before 13:30 IST.
- **Action:** close the threatened side and open a new one at a strike that meets the section 1 bands. Buy the long
  first, so no short is ever left without its long.
- **Limits:** at most one shift per position, only if the position keeps a positive net credit, and the total maximum
  loss stays within the size rule in section 3.
- **Approval:** a shift is a proposal with an Approve button, like an entry. Nothing shifts automatically.

## 6. Costs
- Charges come from `core/charges.py`. Their rates must be checked against Zerodha's current charges page before
  relying on them.
- Expiry net credit is small, so the minimum-credit rule and the slippage gate matter more here than anywhere else.

## 7. Validation
- Log every expiry signal in the forward log, taken or not, with the reason each one was blocked.
- Judge nothing until *proposed* 20 closed trades of the same structure exist. Review after each 10.
- **Pass (proposed):** positive expectancy after costs, and no single loss beyond the size rule.
- **Kill (proposed):** if the pass rule fails after 20 trades, stop the structure and record why.
- Backtests on option data are a sanity check only. They do not prove an edge.

## 8. Decisions (owner asked for the recommended defaults; forward test decides)
1. **Delta band:** 0.12 to 0.15 for each short. Narrow enough to avoid deep-OTM thin credit, wide enough to collect premium.
2. **Take profit:** 50% of credit (matches the current code). Lower targets raise win rate but need more trades.
3. **Time exit:** 14:45 IST. Close before the last-hour gamma spike unless the owner holds to expiry.
4. **Shifts:** off in phase 1. Add them only after the forward test shows the base structure works.
5. **Loss cap, now proportional to capital:**
   - Per structure: at most **0.5% of account value**, about ₹30,000 on ₹60 lakh. Recalculated from live funds.
   - Per lot: the structure's max loss must fit the per-structure cap, divided by lots. Lots are cut until it fits.
   - The current fixed ₹5,000 per lot in `scanner/expiry_engine.py` (`MAX_LOSS_PER_LOT`) would be replaced by this rule.
6. **Paper mode first** for the forward test (20 closed trades), then one lot.

## 9. Sources and limits
These practices are common among experienced expiry sellers. I did not verify them with a study of this market, and
this is not financial advice. The forward test in section 7 is what decides whether any of this works for you.
