import re
import os
import argparse
import csv


def parse_report_value(value):
    """Retorna valor numérico e texto original, preservando valores censurados."""
    raw = value.strip()
    if raw.startswith("<"):
        return None, raw
    try:
        return float(raw.replace(",", "")), raw
    except ValueError:
        return None, raw


def extract_table_value(text, label, unit=None):
    """Extrai uma célula rotulada de tabelas do Vivado sem confundir tabelas."""
    unit_part = rf"\s*\({re.escape(unit)}\)" if unit else ""
    pattern = rf"^\|\s*{re.escape(label)}{unit_part}\s*\|\s*([^|]+?)\s*\|"
    match = re.search(pattern, text, re.MULTILINE)
    if not match:
        return None, None
    return parse_report_value(match.group(1))


def extract_section(text, start_title, end_title):
    """Retorna uma seção do relatório, isolando-a do índice inicial."""
    if start_title not in text:
        return ""
    section = text.rsplit(start_title, 1)[1]
    if end_title in section:
        section = section.split(end_title, 1)[0]
    return section


def table_rows(section):
    """Lê linhas delimitadas por |, ignorando cabeçalhos e separadores."""
    rows = []
    for line in section.splitlines():
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if cells and not all(re.fullmatch(r"[-+ ]*", cell) for cell in cells):
            rows.append(cells)
    return rows


def parse_power_report(report_path):
    with open(report_path, "r", encoding="utf-8") as report_file:
        text = report_file.read()

    row = {
        "source_file": os.path.abspath(report_path),
        "report_type": "vivado_power",
    }

    # Metadados do cabeçalho
    for label, key in (("Tool Version", "tool_version"), ("Date", "report_date"),
                       ("Design", "design"), ("Device", "device"),
                       ("Design State", "design_state"), ("Process", "process")):
        match = re.search(rf"^\|\s*{re.escape(label)}[ \t]*:[ \t]*([^\r\n]*?)[ \t]*$", text, re.MULTILINE)
        row[key] = match.group(1) if match else None

    # Resumo de potência. Os campos _raw conservam, por exemplo, "<0.001".
    for label, key, unit in (
        ("Total On-Chip Power", "total_power_w", "W"),
        ("Dynamic", "dynamic_power_w", "W"),
        ("Device Static", "static_power_w", "W"),
        ("Effective TJA", "effective_tja_c_per_w", "C/W"),
        ("Max Ambient", "max_ambient_c", "C"),
        ("Junction Temperature", "junction_temperature_c", "C"),
    ):
        numeric, raw = extract_table_value(text, label, unit)
        row[key] = numeric
        row[f"{key}_raw"] = raw

    # Campos adicionais do resumo, incluindo orçamento e margem quando disponíveis.
    summary = extract_section(text, "1. Summary", "1.1 On-Chip Components")
    for cells in table_rows(summary):
        if len(cells) < 2 or cells[0] in ("", "Total On-Chip Power"):
            continue
        label = cells[0]
        label = label.replace("(C/W)", " C_PER_W")
        key = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")
        numeric, raw = parse_report_value(cells[1])
        row[f"summary_{key}"] = numeric
        row[f"summary_{key}_raw"] = raw

    # Potência e quantidade usada/disponível de cada componente on-chip.
    components = extract_section(text, "1.1 On-Chip Components", "1.2 Power Supply Summary")
    for cells in table_rows(components):
        if len(cells) < 5 or cells[0] in ("On-Chip", ""):
            continue
        component = re.sub(r"[^a-z0-9]+", "_", cells[0].lower()).strip("_")
        power, power_raw = parse_report_value(cells[1])
        row[f"component_{component}_power_w"] = power
        row[f"component_{component}_power_w_raw"] = power_raw
        for index, suffix in ((2, "used"), (3, "available"), (4, "utilization_pct")):
            numeric, raw = parse_report_value(cells[index])
            row[f"component_{component}_{suffix}"] = numeric
            row[f"component_{component}_{suffix}_raw"] = raw

    for label, key in (("Confidence Level", "confidence_level"),
                       ("Simulation Activity File", "simulation_activity_file"),
                       ("Design Nets Matched", "design_nets_matched")):
        match = re.search(rf"^\|\s*{re.escape(label)}\s*\|\s*([^|\r\n]*?)\s*\|", text, re.MULTILINE)
        row[key] = match.group(1).strip() if match else None

    # Clock constraints: guarda o menor período (frequência mais alta) e os clocks encontrados.
    clock_section = text.split("2.2 Clock Constraints", 1)[-1].rsplit("3. Detailed Reports", 1)[0]
    clocks = re.findall(r"^\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|\s*([\d.]+)\s*\|\s*$", clock_section, re.MULTILINE)
    clock_rows = [(name.strip(), domain.strip(), float(period)) for name, domain, period in clocks
                  if name.strip() != "Clock" and domain.strip() != "Domain"]
    if clock_rows:
        row["clock_names"] = ";".join(item[0] for item in clock_rows)
        row["clock_period_ns"] = min(item[2] for item in clock_rows)
        row["clock_frequency_mhz"] = 1000.0 / row["clock_period_ns"]
    else:
        row["clock_names"] = None
        row["clock_period_ns"] = None
        row["clock_frequency_mhz"] = None

    # Confiança da atividade estimada pelo Vivado, mantida separada da confiança geral.
    for label, key in (("Clock nodes activity", "clock_activity_confidence"),
                       ("I/O nodes activity", "io_activity_confidence"),
                       ("Internal nodes activity", "internal_activity_confidence")):
        match = re.search(rf"^\|\s*{re.escape(label)}\s*\|\s*([^|\r\n]*?)\s*\|", text, re.MULTILINE)
        row[key] = match.group(1).strip() if match else None

    if row["total_power_w"] is None:
        raise ValueError("Não encontrei 'Total On-Chip Power' neste relatório; informe um power.rpt do Vivado.")
    return row



def main():
    parser = argparse.ArgumentParser(
        description="Extrai métricas de potência de um relatório .rpt do Vivado."
    )
    parser.add_argument("report", help="Caminho do relatório power .rpt do Vivado")
    parser.add_argument(
        "--output",
        default="results/power_results.csv",
        help="Caminho do CSV de saída (padrão: results/power_results.csv)",
    )
    args = parser.parse_args()

    if not os.path.isfile(args.report):
        parser.error(f"arquivo não encontrado: {args.report}")

    try:
        row = parse_power_report(args.report)
    except (OSError, ValueError) as error:
        parser.error(str(error))

    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    with open(args.output, "w", newline="", encoding="utf-8") as output_file:
        writer = csv.DictWriter(output_file, fieldnames=row.keys())
        writer.writeheader()
        writer.writerow(row)
    print(f"CSV de potência gerado: {args.output}")


if __name__ == "__main__":
    main()
