// Static reference text, copied from the old dashboard's Guide tab.
export default function Guide() {
  return (
    <div className="guide">
      <div className="caps amber">Reading the option chain</div>

      <h4>Strike, LTP, OI</h4>
      <p>
        <b>Strike</b> is the price level the option gives you the right to buy (call) or sell (put) at. <b>LTP</b> is
        the last traded premium. <b>OI</b> (open interest) is the number of contracts still open. OI rises when new
        positions are opened and falls when they are closed. Volume is the number traded today; it is not the same as
        OI.
      </p>

      <h4>PCR (put-call ratio)</h4>
      <p>
        Total put OI divided by total call OI across all strikes. Above 1 means more put positions are open. Many
        traders read a high PCR as bullish, because heavy put writing suggests sellers expect support, and a low PCR as
        bearish. Treat it as a mood gauge, not a signal on its own.
      </p>

      <h4>Max pain</h4>
      <p>
        The strike where option buyers, in total, would collect the least money if the index closed there at expiry.
        Option writers want to expire near this level. Some traders expect the price to drift toward max pain into
        expiry, but that tendency is weak and inconsistent.
      </p>
      <p>
        <b>Example:</b> max pain 83,200 and Sensex at 83,919. Sensex is about 719 points (0.86%) above max pain. If the
        drift idea holds, that gap suggests mild downward pressure into expiry. It does not mean Sensex will fall to
        83,200. Strong trends and news override max pain, and the gap matters less the closer the market is to a clean
        close at expiry.
      </p>

      <h4>ATM IV and IV percentile</h4>
      <p>
        <b>ATM IV</b> is the implied volatility of the at-the-money options: the market's own estimate of how much the
        index will move, annualised. <b>IV percentile</b> shows where today's ATM IV sits within the last year of
        readings. High (above about 70) means options are expensive relative to recent history; low (below about 30)
        means cheap. The percentile appears only after 20 trading days of readings are stored. Until then it shows how
        many days are collected.
      </p>

      <h4>Spot vs max pain</h4>
      <p>Spot is the live index level. The difference from max pain is shown in points and percent.</p>

      <div className="caps amber" style={{ marginTop: 18 }}>Reading the volumes and OI changes</div>
      <p>
        These are common reading rules. They are heuristics, not guarantees. Test them with the AI backtest before you
        rely on any of them.
      </p>
      <table className="data-table">
        <thead>
          <tr>
            <th>Price</th>
            <th>OI</th>
            <th>Usual reading</th>
          </tr>
        </thead>
        <tbody>
          <tr><td>Up</td><td>Up</td><td>Long buildup: new buyers, bullish</td></tr>
          <tr><td>Down</td><td>Up</td><td>Short buildup: new sellers, bearish</td></tr>
          <tr><td>Up</td><td>Down</td><td>Short covering: sellers exiting, weak bullish</td></tr>
          <tr><td>Down</td><td>Down</td><td>Long unwinding: buyers exiting, weak bearish</td></tr>
        </tbody>
      </table>
      <ul>
        <li>
          <b>High call OI above spot</b> often marks resistance, because call writers defend that level. <b>High put
          OI below spot</b> often marks support, for the same reason.
        </li>
        <li>
          <b>OI change % shown in the table</b> compares with the previous session's close. A large rise in OI at a
          strike with heavy volume means fresh positions are being built there. A fall with heavy volume means
          positions are being closed.
        </li>
        <li>
          <b>Expiry day:</b> OI churns as positions roll and close, so OI-based readings are less reliable in expiry
          week. This matches what the earlier backtest showed.
        </li>
        <li>
          <b>High IV percentile</b> makes buying options expensive, so premium sellers usually have the edge, though
          with more risk. <b>Low IV percentile</b> makes buying cheaper.
        </li>
      </ul>
      <p className="dim">
        Nothing here tells you what to trade. Use these readings to form a view, then size positions and set
        stop-losses before you enter.
      </p>
    </div>
  );
}
