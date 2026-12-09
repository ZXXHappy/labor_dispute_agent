# Worker Rights CN calculator subset

Source: https://github.com/90le/worker-rights-cn

Pinned commit: `1aca0e73818badd03ed2772312c6307fd49ef056`.

Only the deterministic calculator and its source-health import dependency are included, together with the upstream Apache-2.0 LICENSE and NOTICE. No case management, storage, workflow, source cards or knowledge database is bundled. The calculator's source-health import is changed to a package-relative import and its sys.path mutation is removed; calculation/CSV functions are unchanged. HTML reporting/CLI functions are not exposed or used (their optional source-card JSON is deliberately not bundled).

The upstream MCP server is stdio JSON-RPC, exposes `worker_rights.calculate_compensation` without outputSchema, and eagerly imports all domain tools/storage. Our calculation-only FastMCP stdio adapter uses the existing official SDK and directly calls the original `calculate`, `parse_payroll_csv`, `parse_attendance_csv`, and `calculate_overtime`. Additional field schemas are made explicit; no formula is reimplemented. Upstream source_anchors are returned only as provenance metadata, never v4 provision_id.

Original file SHA-256 hashes:

```json
{
  "calculator.py": {
    "source": "plugins/worker-rights-cn/skills/compensation-calculator/scripts/calculate_compensation.py",
    "upstream_sha256": "fa6f0d7d7940ac1b55d21fed42b765d49bc563ec09155975b46f025ea5e7a7c4"
  },
  "source_health.py": {
    "source": "plugins/worker-rights-cn/worker_rights_cn/source_health.py",
    "upstream_sha256": "ed535932d3fede8d30967fab8c9b11a2ced2004a3a83c74f0da1c19e8645685e"
  },
  "LICENSE": {
    "source": "LICENSE",
    "upstream_sha256": "c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4"
  },
  "NOTICE": {
    "source": "NOTICE",
    "upstream_sha256": "1cd8bd77b1e8c6efb7cc38f0582b1268cc49353bfc03583d45800ebc4877063a"
  }
}
```
