"""power-settle：数据清洗、结算对账、多户零售组合核算与定制规则包。

不依赖 powerkit.sim；保留与既有 powerkit.engine.rules 的严格区分——
本地自定义规则包显式标注 status="custom_unverified"，不得冒充官方已核验规则。
"""

from powerkit._exports import lazy_exports

__all__, __getattr__, __dir__ = lazy_exports(
    globals(),
    {
        "CustomRulePack": (".rule_pack", "CustomRulePack"),
        "clean_perform": ("powerkit.cleaner.service", "perform"),
        "clean_process": ("powerkit.cleaner.service", "process"),
        "export_portfolio_markdown": (".portfolio", "export_portfolio_markdown"),
        "export_portfolio_xlsx": (".portfolio", "export_portfolio_xlsx"),
        "export_reconciliation_markdown": (".reconcile", "export_reconciliation_markdown"),
        "export_reconciliation_xlsx": (".reconcile", "export_reconciliation_xlsx"),
        "load_statement_records": (".reconcile", "load_statement_records"),
        "reconcile_items": (".reconcile", "reconcile_items"),
        "run_snapshot_to_items": (".reconcile", "run_snapshot_to_items"),
        "portfolio_to_items": (".portfolio", "portfolio_to_items"),
        "reconcile_run_with_statement": (".reconcile", "reconcile_run_with_statement"),
        "settle_retail_portfolio": (".portfolio", "settle_retail_portfolio"),
        "validate_rule_pack": (".rule_pack", "validate_rule_pack"),
    },
)
