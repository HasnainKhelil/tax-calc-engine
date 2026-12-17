"""Local desktop workbench for illustrative domestic tax scenarios."""

import csv
import sys
import tkinter as tk
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any

from tax_calc_engine import Money, Request, TaxResult, calculate_tax, verify_audit_trail
from tax_calc_engine.exports import safe

MARKETS = {"uk": "GBP", "pk": "PKR", "us": "USD"}
KINDS = {
    "uk": "income dividend gain badr sdrt",
    "pk": "salary dividend fund debt_wht listed_gain deemed_income_tax",
    "us": "income_single income_joint income_head income_separate gain_single gain_joint gain_head gain_separate dividend_wht",
}
SAMPLE = [
    {
        "name": "Domestic default",
        "jurisdiction": "us",
        "kind": "dividend_wht",
        "amount": "10000",
        "date": "2026-12-17",
    },
    {
        "name": "Documented claim",
        "jurisdiction": "us",
        "kind": "dividend_wht",
        "amount": "10000",
        "date": "2026-12-17",
        "portfolio_uk_company": "yes",
        "lob": "pass",
        "ppt": "pass",
        "w8bene": "valid",
    },
]
Case = tuple[str, TaxResult]


def evaluate(row: dict[str, str]) -> Case:
    fields = dict(row)
    market = fields.pop("jurisdiction").lower()
    currency = fields.pop("currency", MARKETS[market]).upper()
    kind = fields.pop("kind").lower()
    name = fields.pop("name", kind)
    day = date.fromisoformat(fields.pop("date"))
    gross = Money(amount=Decimal(fields.pop("amount")), currency=currency)
    fees = Decimal(fields.pop("fees", "0"))
    request = Request(
        jurisdiction=market, kind=kind, gross=gross, fees=fees, facts=tuple(fields.items())
    )
    result = calculate_tax(request, day)
    if not verify_audit_trail(result):
        raise ValueError("Receipt failed replay")
    return name, result


def read_cases(path: Path) -> list[Case]:
    from openpyxl import load_workbook

    if path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as source:
            rows = list(csv.reader(source))
    else:
        book = load_workbook(path, read_only=True)
        try:
            rows = list(book.worksheets[0].values)
        finally:
            book.close()
    if not rows:
        raise ValueError("Empty file")
    keys = [str(v or "").strip().lower() for v in rows[0]]
    if (
        not all(keys)
        or len(set(keys)) != len(keys)
        or not {"jurisdiction", "kind", "amount", "date"} <= set(keys)
    ):
        raise ValueError("Use unique headers including jurisdiction, kind, amount and date.")
    cases = []
    for i, values in enumerate(rows[1:], 2):
        if not any(v is not None and str(v).strip() for v in values):
            continue
        try:
            data = {
                k: v.date().isoformat() if isinstance(v, datetime) else str(v).strip()
                for k, v in zip(keys, values, strict=True)
                if v is not None and str(v).strip()
            }
            cases.append(evaluate(data))
        except Exception as exc:
            raise ValueError(f"Row {i} — {exc}") from exc
    if not cases:
        raise ValueError("No scenarios found")
    return cases


def rate(r: TaxResult) -> Decimal:
    return r.net_tax / r.request.gross.amount if r.request.gross.amount else Decimal(0)


def excel(path: Path, cases: list[Case]) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    book = Workbook()
    sheet = book.active
    sheet.title = "Illustrative scenarios"
    sheet.append(
        [
            "Scenario",
            "Market",
            "Kind",
            "Date",
            "Currency",
            "Gross",
            "Fees",
            "Tax",
            "Net",
            "Rate",
            "Tie-out",
            "Receipt SHA-256",
            "Facts",
        ]
    )
    detail = book.create_sheet("Rule trace")
    detail.append(
        ["Scenario", "Step", "Rule", "Version", "Output", "Explanation", "Receipt SHA-256"]
    )
    for name, r in cases:
        q = r.request
        sheet.append(
            [
                safe(name),
                q.jurisdiction,
                q.kind,
                r.as_of_date,
                q.gross.currency,
                q.gross.amount,
                q.fees,
                r.net_tax,
                r.net_proceeds,
                rate(r),
                r.tie_out,
                r.receipt_hash,
                safe(str(dict(q.facts))),
            ]
        )
        for step in r.trace:
            detail.append(
                [
                    safe(name),
                    step.step_id,
                    step.rule_id,
                    step.rule_version,
                    step.output_amount,
                    safe(step.explanation),
                    r.receipt_hash,
                ]
            )
    for ws, widths in [
        (sheet, [26, 12, 22, 16, 12, 19, 16, 19, 19, 13, 12, 70, 65]),
        (detail, [26, 10, 35, 22, 18, 80, 70]),
    ]:
        ws.freeze_panes = "B2"
        ws.auto_filter.ref = ws.dimensions
        for i, width in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = width
        for cell in ws[1]:
            cell.fill = PatternFill("solid", fgColor="113453")
            cell.font = Font(color="FFFFFF", bold=True)
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                if cell.column in ((6, 7, 8, 9, 10) if ws == sheet else (5,)):
                    cell.number_format = "0.00%" if cell.column == 10 else "#,##0.00"
    book.save(path)


def pdf(path: Path, cases: list[Case]) -> None:
    from textwrap import wrap

    from reportlab.pdfgen.canvas import Canvas

    doc = Canvas(str(path), pagesize=(612, 792))
    for name, r in cases:
        q = r.request

        def header(name: str = name, q: Request = q, r: TaxResult = r) -> None:
            doc.setFillColor("#11263e")
            doc.rect(0, 675, 612, 117, fill=1, stroke=0)
            doc.setFillColor("#66ead7")
            doc.setFont("Helvetica-Bold", 11)
            doc.drawString(36, 756, "TAX CALC ENGINE    /    ILLUSTRATIVE SCENARIO")
            doc.setFillColor("white")
            doc.setFont("Helvetica-Bold", 18)
            doc.drawString(36, 719, name[:43])
            doc.setFont("Helvetica", 11)
            doc.drawString(
                36,
                695,
                f"{q.jurisdiction.upper()}   /   {q.kind}   /   {r.as_of_date}   /   {q.gross.currency}",
            )
            doc.setFillColor("#11263e")
            doc.setFont("Helvetica", 9)
            doc.drawString(36, 38, "Research preview only. Verify all assumptions before use.")
            doc.drawRightString(572, 38, str(doc.getPageNumber()))

        header()
        y = 638
        for label, value in [
            ("Gross", q.gross.amount),
            ("Fees", q.fees),
            ("Tax", r.net_tax),
            ("Net proceeds", r.net_proceeds),
        ]:
            doc.setFont("Helvetica-Bold", 13)
            doc.drawString(36, y, label)
            doc.drawRightString(572, y, f"{value:,.2f}")
            y -= 25
        lines = [
            f"Effective rate   {rate(r):.2%}     /     Tie-out   {r.tie_out}",
            f"Receipt   {r.receipt_hash}",
            f"Facts   {dict(q.facts)}",
            "RULE TRACE",
        ]
        lines.extend(
            f"{step.step_id}. {step.rule_id}   /   {step.output_amount}   /   {step.explanation}"
            for step in r.trace
        )
        for line in lines:
            for part in wrap(line, 82):
                if y < 70:
                    doc.showPage()
                    header()
                    y = 638
                doc.setFont("Helvetica", 10)
                doc.drawString(36, y, part)
                y -= 16
            y -= 9
        doc.showPage()
    doc.save()


class Workbench:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title("Tax Calc Engine   /   Scenario studio")
        root.geometry("1140x745")
        root.minsize(990, 680)
        self.dark = True
        self.cases = [evaluate(row) for row in SAMPLE]
        self.index = 1
        self.fields = {
            key: tk.StringVar(value=value)
            for key, value in {
                "name": "My scenario",
                "jurisdiction": "uk",
                "kind": "income",
                "date": "2026-12-17",
                "amount": "50000",
                "facts": "",
            }.items()
        }
        self.build()

    def build(self) -> None:
        for child in self.root.winfo_children():
            child.destroy()
        bg, panel, ink, muted, accent, field = (
            ("#091524", "#112439", "#edf5ff", "#a4b9d1", "#58dfc4", "#1b354e")
            if self.dark
            else ("#eaf0f6", "#ffffff", "#102a43", "#48617a", "#007965", "#e3edf6")
        )
        self.colors = (bg, panel, ink, muted, accent, field)
        self.root.configure(bg=bg)

        def frame(parent: Any, color: str, **kw: Any) -> tk.Frame:
            f = tk.Frame(parent, bg=color)
            f.pack(**kw)
            return f

        def label(
            parent: Any, text: str, size: int = 10, color: str = ink, **kw: Any
        ) -> tk.Label:
            w = tk.Label(
                parent,
                text=text,
                bg=parent["bg"],
                fg=color,
                font=("Segoe UI", size, "bold"),
                anchor="w",
            )
            w.pack(**kw)
            return w

        def button(
            parent: Any, text: str, action: Any, primary: bool = False, **kw: Any
        ) -> None:
            tk.Button(
                parent,
                text=text,
                command=action,
                font=("Segoe UI", 10, "bold"),
                bg=accent if primary else field,
                fg=bg if primary else ink,
                activebackground="#79c7ff",
                activeforeground="#071729",
                bd=0,
                padx=14,
                pady=7,
                cursor="hand2",
            ).pack(**kw)

        head = frame(self.root, bg, fill="x", padx=24, pady=16)
        label(head, "T /", 19, accent, side="left")
        label(head, "Tax Calc Engine", 17, side="left", padx=10)
        for title, action in [
            ("Light mode" if self.dark else "Dark mode", self.theme),
            ("PDF", lambda: self.save(".pdf")),
            ("Excel", lambda: self.save(".xlsx")),
            ("Import CSV / XLSX", self.load),
            ("Demo", self.demo),
        ]:
            button(head, title, action, side="right", padx=3)
        label(
            self.root,
            "Illustrative rules only    /    Local calculations    /    Verify before use",
            10,
            muted,
            side="bottom",
            pady=10,
        )
        left = frame(self.root, panel, side="left", fill="y", padx=(24, 16))
        label(left, "New scenario", 15, anchor="w", padx=20, pady=(14, 6))
        style = ttk.Style()
        style.theme_use("clam")
        style.configure(
            "TCombobox",
            foreground=ink,
            fieldbackground=field,
            arrowcolor=accent,
            background=field,
        )
        style.map(
            "TCombobox", fieldbackground=[("readonly", field)], foreground=[("readonly", ink)]
        )
        for key, title in zip(
            self.fields,
            [
                "Scenario name",
                "Market   /   uk · pk · us",
                "Calculation",
                "Event date   /   YYYY-MM-DD",
                "Gross amount",
                "Facts   /   key=value, key=value",
            ],
        ):
            label(left, title, 10, muted, anchor="w", padx=20, pady=(6, 3))
            if key in ("jurisdiction", "kind"):
                combo = ttk.Combobox(
                    left,
                    textvariable=self.fields[key],
                    state="readonly",
                    font=("Segoe UI", 11),
                    width=27,
                )
                combo.pack(padx=20, ipady=3)
                if key == "jurisdiction":
                    combo["values"] = tuple(MARKETS)
                    combo.bind("<<ComboboxSelected>>", lambda e: self.market())
                else:
                    self.kind = combo
                    combo["values"] = KINDS[self.fields["jurisdiction"].get()].split()
            else:
                tk.Entry(
                    left,
                    textvariable=self.fields[key],
                    font=("Segoe UI", 11),
                    bg=field,
                    fg=ink,
                    insertbackground=ink,
                    bd=0,
                    width=29,
                ).pack(padx=20, ipady=6)
        self.hint = label(left, "", 9, accent, anchor="w", padx=20, pady=6)
        self.kind.bind("<<ComboboxSelected>>", lambda e: self.help())
        self.help()
        button(left, "Calculate & add   +", self.add, True, fill="x", padx=20, pady=6)
        button(left, "Clear scenarios", self.clear, fill="x", padx=20)
        right = frame(self.root, bg, side="left", fill="both", expand=True, padx=(0, 24))
        self.heading = label(right, "", 15, fill="x", pady=(0, 10))
        cards = frame(right, bg, fill="x")
        self.metrics = []
        for i, title in enumerate(["TAX DUE", "NET PROCEEDS", "EFFECTIVE RATE"]):
            cards.columnconfigure(i, weight=1, uniform="card")
            card = tk.Frame(cards, bg=panel)
            card.grid(row=0, column=i, sticky="ew", padx=(0, 8 if i < 2 else 0))
            label(card, title, 9, muted, anchor="w", padx=12, pady=(12, 3))
            self.metrics.append(
                label(card, "", 16, accent if i == 1 else ink, fill="x", padx=12, pady=(0, 12))
            )
        label(
            right, "Compare scenarios    /    effective tax rate", 11, anchor="w", pady=(16, 6)
        )
        holder = frame(right, panel, fill="both", expand=True)
        bar = tk.Scrollbar(holder)
        bar.pack(side="right", fill="y")
        self.chart = tk.Canvas(
            holder, height=150, bg=panel, highlightthickness=0, yscrollcommand=bar.set
        )
        self.chart.pack(fill="both", expand=True)
        bar.configure(command=self.chart.yview)
        self.chart.bind("<Configure>", lambda e: self.draw())
        self.chart.bind("<Button-1>", lambda e: self.select(int(self.chart.canvasy(e.y) // 48)))
        self.chart.bind(
            "<MouseWheel>", lambda e: self.chart.yview_scroll(-int(e.delta / 120), "units")
        )
        label(
            right, "Calculation trace    /    selected scenario", 11, anchor="w", pady=(14, 6)
        )
        tray = frame(right, panel, fill="x")
        self.trace = tk.Text(
            tray,
            height=7,
            wrap="word",
            padx=14,
            pady=10,
            bg=panel,
            fg=ink,
            font=("Segoe UI", 10),
            bd=0,
        )
        scroll = tk.Scrollbar(tray, command=self.trace.yview)
        scroll.pack(side="right", fill="y")
        self.trace.configure(yscrollcommand=scroll.set)
        self.trace.pack(fill="x")
        self.draw()

    def market(self) -> None:
        options = KINDS[self.fields["jurisdiction"].get()].split()
        self.kind["values"] = options
        self.kind.current(0)
        self.fields["facts"].set("")
        self.help()

    def help(self) -> None:
        market = self.fields["jurisdiction"].get()
        kind = self.fields["kind"].get()
        example = {
            "listed_gain": "acquired=2025-01-01, atl=ATL",
            "fund": "debt_share=0.5",
            "dividend_wht": "w9=valid",
            "dividend": "atl=ATL" if market == "pk" else "prior_taxable=0",
        }.get(kind, "prior_taxable=0" if kind.startswith("gain") else "Facts optional")
        self.hint.config(text=f"{MARKETS[market]}   /   {example}")

    def theme(self) -> None:
        self.dark = not self.dark
        self.build()

    def draw(self) -> None:
        bg, _panel, ink, muted, accent, field = self.colors
        chart = self.chart
        chart.delete("all")
        w = chart.winfo_width()
        chart.configure(scrollregion=(0, 0, w, len(self.cases) * 48))
        for i, (name, r) in enumerate(self.cases):
            y = i * 48
            if i == self.index:
                chart.create_rectangle(0, y, w, y + 48, fill=field, outline="")
            chart.create_text(
                14, y + 15, text=name[:23], fill=ink, anchor="w", font=("Segoe UI", 10, "bold")
            )
            chart.create_text(
                14,
                y + 33,
                text=f"{r.request.kind}  ·  {r.request.gross.currency}",
                fill=muted,
                anchor="w",
                font=("Segoe UI", 9),
            )
            chart.create_line(216, y + 24, w - 90, y + 24, width=8, fill=bg)
            chart.create_line(
                216,
                y + 24,
                216 + max(0, w - 306) * min(1, max(0, float(rate(r)))),
                y + 24,
                width=8,
                fill=accent if i == self.index else "#639cf5",
            )
            chart.create_text(
                w - 14,
                y + 24,
                text=f"{rate(r):.2%}",
                anchor="e",
                fill=ink,
                font=("Segoe UI", 10, "bold"),
            )
        trace = "Import a file or add a scenario to begin."
        values = ["—"] * 3
        title = "Scenario studio"
        if self.cases:
            name, r = self.cases[self.index]
            q = r.request
            title = f"{name[:28]}   /   {q.gross.currency}   ·   {r.as_of_date}"
            values = [f"{r.net_tax:,.2f}", f"{r.net_proceeds:,.2f}", f"{rate(r):.2%}"]
            trace = f"Gross {q.gross.amount:,}   ·   Fees {q.fees:,}   ·   Tax {r.net_tax:,}   ·   Net {r.net_proceeds:,}   ·   Tie-out {r.tie_out}\n"
            trace += "\n".join(
                f"{s.step_id}    {s.rule_id}    {s.output_amount:,}    {s.explanation}"
                for s in r.trace
            )
            trace += f"\nFacts   {dict(q.facts)}\nSHA-256   {r.receipt_hash}"
        self.heading.config(text=title)
        for label, value in zip(self.metrics, values):
            label.config(text=value)
        self.trace.config(state="normal")
        self.trace.delete("1.0", "end")
        self.trace.insert("end", trace)
        self.trace.config(state="disabled")

    def select(self, index: int) -> None:
        if 0 <= index < len(self.cases):
            self.index = index
            self.draw()

    def append(self, rows: list[Case]) -> None:
        self.cases.extend(rows)
        self.select(len(self.cases) - 1)
        self.chart.yview_moveto(1)

    def demo(self) -> None:
        self.append([evaluate(row) for row in SAMPLE])

    def clear(self) -> None:
        if self.cases and messagebox.askyesno(
            "Clear scenarios", "Remove all scenarios from this window?"
        ):
            self.cases.clear()
            self.draw()

    def add(self) -> None:
        try:
            row = {k: v.get().strip() for k, v in self.fields.items()}
            for pair in filter(None, row.pop("facts").split(",")):
                key, value = (s.strip() for s in pair.split("=", 1))
                if key in row or key in ("currency", "fees", "facts") or not key:
                    raise ValueError("Use distinct fact names")
                row[key] = value
            self.append([evaluate(row)])
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(
                "Check your inputs",
                f"Use a decimal amount, ISO date and key=value facts.\n{exc}",
            )

    def load(self) -> None:
        path = filedialog.askopenfilename(filetypes=[("Scenarios", "*.csv *.xlsx")])
        if path:
            try:
                self.append(read_cases(Path(path)))
            except Exception as exc:  # noqa: BLE001
                messagebox.showerror("Import failed", str(exc))

    def save(self, suffix: str) -> None:
        if not self.cases:
            messagebox.showinfo("No scenarios", "Add a scenario first.")
            return
        path = filedialog.asksaveasfilename(
            defaultextension=suffix, filetypes=[("Report", "*" + suffix)]
        )
        if path:
            try:
                (excel if suffix == ".xlsx" else pdf)(Path(path), self.cases)
                messagebox.showinfo("Report saved", path)
            except Exception as exc:  # noqa: BLE001
                messagebox.showerror("Export failed", str(exc))


def main() -> None:
    root = tk.Tk()
    app = Workbench(root)
    if "--smoke-test" in sys.argv:
        root.update()
        app.theme()
        root.update()
        app.select(0)
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmp:
            excel(Path(tmp) / "check.xlsx", app.cases)
            pdf(Path(tmp) / "check.pdf", app.cases)
            if not all(
                (Path(tmp) / file).stat().st_size for file in ("check.xlsx", "check.pdf")
            ):
                raise RuntimeError("Empty report")
        root.destroy()
        return
    root.mainloop()


if __name__ == "__main__":
    main()
