/* The BUOD workspace (CONTRACTS.md §57.2): headline KPIs over the balance
 * check plus the full BalanceSheet with a page-level default view (CASD points,
 * 12 months, balance). CASD editing needs a branch; Enterprise Data shows the
 * branch hint and the shared branch modal. §64.1: a "Quote" action (admins,
 * BUOD planners and planners) opens the ATP / CTP modal; the detail drawer can
 * open it on its node.
 */
import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Tooltip } from "antd";
import type { Role, Worksheet } from "../../api";
import { useAuth } from "../../app/auth";
import { scenarioLabel, useScenario } from "../../app/scenario";
import { Card, KpiTile, PageHeader } from "../../components";
import BalanceSheet, { type BalanceStats } from "../workbooks/BalanceSheet";
import { BranchModal } from "../workbooks/SimulateBar";
import QuoteModal from "./QuoteModal";
import "../workbooks/workbooks.css";

/** Roles that may quote (§64.1): the planners who answer promise dates, plus administrators. */
const QUOTE_ROLES: ReadonlySet<Role | string> = new Set<Role>(["admin", "buod", "planner"]);

export default function BalancePage() {
  const { t } = useTranslation("workbooks");
  const { user } = useAuth();
  const { sid, current, isBase, lockedBy, version, loaded } = useScenario();
  const [stats, setStats] = useState<BalanceStats | null>(null);
  const [branchOpen, setBranchOpen] = useState(false);
  const [quote, setQuote] = useState<{ open: boolean; node: string }>({ open: false, node: "" });
  const canQuote = !!user && QUOTE_ROLES.has(user.role);

  // the page's own view: a virtual balance worksheet, never saved
  const ws = useMemo<Worksheet>(
    () => ({
      id: "__balance_page",
      name: t("balance.pageTitle"),
      kind: "balance",
      balance: { level: "CASD", months: 12, measure: "both", only_short: false },
    }),
    [t],
  );

  const openQuote = (node = "") => setQuote({ open: true, node });

  return (
    <div className="ds-page ds-page--fluid ds-page--fill">
      <PageHeader
        kind="balance"
        object={t("balance.object")}
        title={t("balance.pageTitle")}
        meta={
          <>
            {t("page.scenario")}
            <b>{scenarioLabel(current, sid)}</b>
            {` · ${t("balance.pageMeta")}`}
          </>
        }
        actions={
          canQuote || isBase || lockedBy ? (
            <>
              {canQuote ? (
                <Tooltip title={t("balance.quote.buttonTip")}>
                  <Button onClick={() => openQuote()} disabled={!loaded}>
                    {t("balance.quote.button")}
                  </Button>
                </Tooltip>
              ) : null}
              {isBase || lockedBy ? <Button onClick={() => setBranchOpen(true)}>{t("balance.branch")}</Button> : null}
            </>
          ) : undefined
        }
      />
      <div className="ds-kpis" style={{ marginBottom: 12 }}>
        <KpiTile label={t("balance.kpi.shortNodes")} value={stats?.shortNodes ?? null} />
        <KpiTile label={t("balance.kpi.shortageTotal")} value={stats?.shortageTotal ?? null} />
        <KpiTile label={t("balance.kpi.coverage")} value={stats?.coverage === null || stats?.coverage === undefined ? null : Math.round(stats.coverage)} suffix="%" good="up" />
      </div>
      <Card fill flush>
        <BalanceSheet
          ws={ws}
          sid={sid}
          version={version}
          isBase={isBase}
          lockedBy={lockedBy}
          onBranch={() => setBranchOpen(true)}
          onStats={setStats}
          onQuote={canQuote ? openQuote : undefined}
        />
      </Card>
      <BranchModal open={branchOpen} parentSid={sid} onClose={() => setBranchOpen(false)} />
      {canQuote ? <QuoteModal open={quote.open} sid={sid} initialNode={quote.node} onClose={() => setQuote((q) => ({ ...q, open: false }))} /> : null}
    </div>
  );
}
