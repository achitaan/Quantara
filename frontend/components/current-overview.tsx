"use client";

import { useState, type Ref } from "react";
import type { ToolId } from "@/lib/research-tools";
import type { Portfolio } from "@/lib/client";

export function CurrentHero({
  portfolios,
  portfolio,
  onSelect,
  titleRef,
}: {
  portfolios: Portfolio[];
  portfolio?: Portfolio;
  onSelect: (id: string) => void;
  titleRef?: Ref<HTMLHeadingElement>;
}) {
  const cash = portfolio
    ? new Intl.NumberFormat("en-CA", {
        style: "currency",
        currency: portfolio.currency,
        currencyDisplay: "narrowSymbol",
        minimumFractionDigits: Number.isInteger(portfolio.balance.cash) ? 0 : 2,
        maximumFractionDigits: 2,
      }).format(portfolio.balance.cash)
    : "—";
  return (
    <section className="current-hero" aria-labelledby="current-title">
      <div className="current-hero-copy">
        <p className="eyebrow">PORTFOLIO</p>
        <h1 id="current-title" ref={titleRef} tabIndex={-1}>
          {portfolio?.name || "Your portfolio"}
        </h1>
        <p className="current-intro">
          A more considered approach
          <br />
          to what’s next.
        </p>
        {portfolios.length > 1 && (
          <label className="current-portfolio-selector">
            <span>Active portfolio</span>
            <select
              value={portfolio?.id || ""}
              onChange={(e) => onSelect(e.target.value)}
            >
              {portfolios.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name} · {p.currency}
                </option>
              ))}
            </select>
          </label>
        )}
        <div className="current-cash" aria-live="polite" aria-atomic="true">
          <p>
            Recorded cash{" "}
            <span
              className="cash-info"
              title="Cash recorded in the transaction ledger. Excludes holdings value."
              aria-hidden="true"
            >
              i
            </span>
          </p>
          <strong>
            {cash}
            {portfolio && <span> {portfolio.currency}</span>}
          </strong>
          <small>
            {portfolio
              ? "Excludes holdings value"
              : "Create a portfolio to start your ledger"}
          </small>
        </div>
      </div>
      <div className="current-manifesto" aria-hidden="true">
        <p>
          DISCIPLINE
          <br />
          CLARITY
          <br />A BRIGHTER TOMORROW
        </p>
        <span>—</span>
        <blockquote>
          Same currents.
          <br />A calmer you.
        </blockquote>
      </div>
    </section>
  );
}

export function RecordedHoldings({ portfolio }: { portfolio: Portfolio }) {
  const [sort, setSort] = useState<{
    key: "asset" | "shares";
    direction: "ascending" | "descending";
  }>({ key: "asset", direction: "ascending" });
  const holdings = Object.entries(portfolio?.balance.holdings || {}).sort(
    ([a, qa], [b, qb]) => {
      const comparison = sort.key === "asset" ? a.localeCompare(b) : qa - qb;
      return sort.direction === "ascending" ? comparison : -comparison;
    },
  );
  const sortBy = (key: "asset" | "shares") =>
    setSort((previous) => ({
      key,
      direction:
        previous.key === key && previous.direction === "ascending"
          ? "descending"
          : "ascending",
    }));

  return (
    <div className="table-scroll">
      <table className="holdings-table">
        <caption className="sr-only">
          Recorded holdings for {portfolio?.name}
        </caption>
        <thead>
          <tr>
            <th
              scope="col"
              aria-sort={sort.key === "asset" ? sort.direction : "none"}
            >
              <button type="button" onClick={() => sortBy("asset")}>
                Asset{" "}
                <span aria-hidden="true">
                  {sort.key === "asset"
                    ? sort.direction === "ascending"
                      ? "↑"
                      : "↓"
                    : "↕"}
                </span>
              </button>
            </th>
            <th
              scope="col"
              aria-sort={sort.key === "shares" ? sort.direction : "none"}
            >
              <button type="button" onClick={() => sortBy("shares")}>
                Shares{" "}
                <span aria-hidden="true">
                  {sort.key === "shares"
                    ? sort.direction === "ascending"
                      ? "↑"
                      : "↓"
                    : "↕"}
                </span>
              </button>
            </th>
            <th scope="col">Record</th>
          </tr>
        </thead>
        <tbody>
          {holdings.map(([symbol, quantity]) => (
            <tr key={symbol}>
              <th scope="row">
                <span className="current-asset-mark" aria-hidden="true">
                  {symbol.slice(0, 2)}
                </span>
                <span>
                  {symbol}
                  <small>Recorded holding</small>
                </span>
              </th>
              <td>
                {new Intl.NumberFormat("en-CA", {
                  maximumFractionDigits: 6,
                  minimumFractionDigits: 2,
                }).format(quantity)}
              </td>
              <td>Transaction ledger</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function Holdings({
  portfolios,
  portfolio,
  onSelect,
  open,
}: {
  portfolios: Portfolio[];
  portfolio?: Portfolio;
  onSelect: (id: string) => void;
  open: (id: ToolId) => void;
}) {
  const cash = portfolio
    ? new Intl.NumberFormat("en-CA", {
        style: "currency",
        currency: portfolio.currency,
        currencyDisplay: "narrowSymbol",
        minimumFractionDigits: Number.isInteger(portfolio.balance.cash) ? 0 : 2,
        maximumFractionDigits: 2,
      }).format(portfolio.balance.cash)
    : "—";
  return (
    <div className="holdings-tool">
      {portfolio ? (
        <>
          <div className="holdings-summary">
            <label className="field">
              <span>Active portfolio</span>
              <select
                value={portfolio.id}
                onChange={(event) => onSelect(event.target.value)}
              >
                {portfolios.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.name}
                  </option>
                ))}
              </select>
            </label>
            <div className="current-cash" aria-live="polite">
              <span>Recorded cash</span>
              <strong>
                {cash} <small>{portfolio.currency}</small>
              </strong>
              <small>Excludes holdings value</small>
            </div>
          </div>
          {Object.keys(portfolio.balance.holdings).length ? (
            <RecordedHoldings portfolio={portfolio} />
          ) : (
            <p>No holdings recorded yet.</p>
          )}
          <div className="tool-links">
            <button onClick={() => open("ledger")}>Manage transactions</button>
            <button onClick={() => open("risk")}>Analyze portfolio risk</button>
          </div>
        </>
      ) : (
        <div className="tool-empty">
          <p>Create a portfolio to start recording cash and holdings.</p>
          <button onClick={() => open("portfolio-create")}>
            Create portfolio
          </button>
          <button onClick={() => open("demo")}>Try demo data</button>
        </div>
      )}
    </div>
  );
}
