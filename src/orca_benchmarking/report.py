# ============================================================
# ORCA benchmarking report, for any type of ORCA calculation
#
# This script:
#   * Works out which calculation the benchmark ran (DFT, TD-DFT,
#     MP2, CCSD(T), STEOM, ...) from the ORCA output files
#   * Shows the timings that belong to that calculation:
#       - whole job: run time, speedup, jobs per core-hour
#       - where the time went, stage by stage
#       - computing done per core-hour, for every part side by side
#       - each repeated step: time, speedup, steps per core-hour
#   * Adds CPU efficiency and memory from SLURM (sacct) or PBS (qstat)
#   * Writes an interactive HTML page and a CSV file for each test, so
#     that different calculations are never in the same report
#
# orca-benchmark-report-opt (report_opt.py) is the older report. It
# covers the SCF and geometry steps only.
# ============================================================

import argparse
import csv
import html
import re
import statistics
import subprocess
import sys
from pathlib import Path

import plotly.graph_objects as go
from plotly.subplots import make_subplots
from tqdm import tqdm

from .pbs import JOB_ID_FILE, pbs_usage
from .report_opt import SLURM_FILE_REGEX, parse_sacct_data, run_sacct
from .timings import STEPS, UNTIMED, parse_orca_output

BENCH_DIR_NAME = "orca_benchmarking"
RUN_DIR_REGEX = re.compile(r"^(\d+)cores$")

# ------------------------------------------------------------
# Colours: one per role, the same in every plot
# ------------------------------------------------------------
BLUE, GREY = "#257de0", "#c2c2c2"
STAGE_COLOURS = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2"]
OTHER_COLOUR = "#666666"
OTHER = "Other timed parts"
# Light to dark: little to much computing per core-hour
SCALE = [[0.0, "#f3f8fe"], [0.25, "#b6d5f8"], [0.5, "#6aabf1"], [0.75, "#257de0"], [1.0, "#0f4a96"]]

# Stages that a repeated step already describes
STEP_STAGES = {
    "SCF iterations", "SCF gradient", "SCF response (CP-SCF)", "TD-DFT iterations", "TD-DFT gradient",
    "CIS for STEOM iterations", "CCSD iterations", "Triples correction (T)", "EOM", "IP-EOM + EA-EOM",
    "STEOM iterations", "Hessian right-hand sides", "Hessian terms", "MP2", "CASSCF",
}
FONT = "Helvetica Neue, Helvetica, Arial, sans-serif"


class ReportError(Exception):
    """A test that can't be reported. The other tests still are."""


# ------------------------------------------------------------
# Find the tests: every test is a folder of <N>cores folders
# ------------------------------------------------------------
def find_tests(folders):
    """
    Return the benchmark folder of every test.

    Without folders to look in, this is ./orca_benchmarking, or else every
    orca_benchmarking folder up to two levels down.
    """
    here = Path(BENCH_DIR_NAME)
    if not folders:
        if here.is_dir():
            return [here]
        tests = sorted(p for pattern in ("*/", "*/*/") for p in Path().glob(pattern + BENCH_DIR_NAME) if p.is_dir())
        if not tests:
            sys.exit(f"❌ No {BENCH_DIR_NAME}/ folder here or in the folders below. Give the test folders with --root")
        return tests

    tests = []
    for folder in map(Path, folders):
        if not folder.is_dir():
            sys.exit(f"❌ {folder}/ not found")
        inside = folder / BENCH_DIR_NAME
        tests.append(inside if inside.is_dir() else folder)
    return tests


def test_folder(root):
    """The folder that names a test: the one that holds orca_benchmarking."""
    return root.resolve().parent if root.name == BENCH_DIR_NAME else root.resolve()


def test_name(root):
    """A short name for a test, from its path below the current directory."""
    folder = test_folder(root)
    try:
        return "_".join(folder.relative_to(Path.cwd()).parts) or folder.name
    except ValueError:
        return folder.name


def report_folder(root, out, several):
    """Where the report of a test goes: beside the test, or in its own folder in --out."""
    if out:
        return Path(out) / test_name(root) if several else Path(out)
    return root.parent / ("report" if root.name == BENCH_DIR_NAME else f"report_{root.name}")


# ------------------------------------------------------------
# Collect the runs
# ------------------------------------------------------------
def find_runs(root):
    """Return {cores: path of orca.out} for every <N>cores folder in root."""
    runs = {}
    for folder in root.iterdir():
        m = RUN_DIR_REGEX.match(folder.name)
        if m and (folder / "orca.out").is_file():
            runs[int(m.group(1))] = folder / "orca.out"
    return dict(sorted(runs.items()))


def find_job_ids(root):
    """Return {cores: SLURM job id}, using the newest slurm-<jobid>_<cores>.out."""
    jobs = {}
    for path in root.iterdir():
        m = SLURM_FILE_REGEX.fullmatch(path.name)
        if m:
            cores, jobid = int(m.group(2)), int(m.group(1))
            jobs[cores] = max(jobid, jobs.get(cores, 0))
    return jobs


def collect_usage(root, runs):
    """
    Return {cores: (elapsed s, CPU s, memory GB)} from PBS or SLURM.

    A run that has a PBS job id in its folder ran on PBS. The others ran on SLURM.
    """
    jobs, usage = find_job_ids(root), {}
    for cores in runs:
        folder = root / f"{cores}cores"
        try:
            if (folder / JOB_ID_FILE).is_file():
                usage[cores] = pbs_usage(folder)
            elif cores in jobs:
                usage[cores] = parse_sacct_data(run_sacct(jobs[cores], cores))
            else:
                print(f"⚠️  No SLURM or PBS job found for {cores} cores, so no CPU efficiency or memory")
        except (OSError, ValueError, LookupError, TypeError, subprocess.SubprocessError) as error:
            print(f"⚠️  No CPU efficiency or memory for {cores} cores: {error}")
    return usage


def same_calculation(run, reference):
    """
    True if two runs did the same calculation.

    A run that did not finish may not have reached every part of it, so it only
    has to show nothing that the reference run lacks.
    """
    if run.calculation == reference.calculation:
        return True
    return (not run.finished
            and run.flags <= reference.flags
            and run.treatment in ("", reference.treatment)
            and set(run.eom) <= set(reference.eom))


def check_same_calculation(runs):
    """Return the calculation of a test. Its runs must all have done the same one."""
    reference = max(runs.values(), key=lambda r: (r.finished, len(r.flags), len(r.eom)))
    if all(same_calculation(run, reference) for run in runs.values()):
        return reference

    kinds = {}
    for cores, run in runs.items():
        kinds.setdefault(run.calculation, []).append(str(cores))
    lines = "\n".join(f"     {kind}: {', '.join(cores)} cores" for kind, cores in kinds.items())
    raise ReportError("These runs are not all the same calculation, so their times can't be compared:\n"
                      f"{lines}\n   Put each calculation in its own folder. Each one then gets its own report.")


def step_names(rows, reference):
    """The steps that this benchmark has, with their names: {step: name}."""
    # A step that takes less than 0.01 s is too short for ORCA's own timings
    names = {key: name for key, name in STEPS.items() if any((r.get(f"{key}_time") or 0) >= 0.01 for r in rows)}
    if reference.treatment and "tddft" in names:
        names["tddft"] = "CIS iteration"
    return names


def make_row(cores, run, usage):
    """Put the timings of one run into a flat dictionary (one row of the CSV)."""
    row = {
        "cores": cores,
        "calculation": run.calculation,
        "orca_version": run.version,
        "finished": run.finished,
        "run_time_s": run.run_time,
        "core_hours": run.run_time * cores / 3600.0 if run.run_time else None,
        "jobs_per_core_hour": 3600.0 / (run.run_time * cores) if run.run_time else None,
        "time_cost_score": None,
        "timed_pct": run.coverage,
        "cpu_eff": None,
        "rss_gb": None,
    }
    if usage:
        elapsed, cpu, row["rss_gb"] = usage
        row["cpu_eff"] = cpu / (elapsed * cores) * 100.0 if elapsed else None

    for key, times in run.steps.items():
        mean = statistics.mean(times)
        row[f"{key}_count"] = len(times)
        row[f"{key}_time"] = mean
        row[f"{key}_std"] = statistics.pstdev(times)
        # Work per unit of allocation. Every run does the same calculation, so the
        # highest value is the core count that gets the most out of each core-hour.
        row[f"{key}_steps_per_core_hour"] = 3600.0 / (mean * cores) if mean > 0 else None
    return row


def add_scores(rows):
    """Add the time x cost score of the whole job."""
    time_cost = {r["cores"]: r["run_time_s"] * r["core_hours"] for r in rows if r["run_time_s"]}
    for row in rows:
        if row["cores"] in time_cost:
            row["time_cost_score"] = 100.0 * min(time_cost.values()) / time_cost[row["cores"]]


def add_speedups(rows, baseline):
    """Add t(baseline) / t(N) for the whole job and for every step."""
    base = next((r for r in rows if r["cores"] == baseline), None)
    for row in rows:
        for name in ["run"] + list(STEPS):
            column = "run_time_s" if name == "run" else f"{name}_time"
            if base and base.get(column) and row.get(column):
                row[f"{name}_speedup"] = base[column] / row[column]
    return base is not None


# ------------------------------------------------------------
# Figure
# ------------------------------------------------------------
def group_stages(runs):
    """
    Return ([(stage, colour)], {cores: {stage: seconds}}), largest stages kept.

    Up to seven stages get a colour of their own, if they take 2% of any run. The
    rest are added together, so that every colour in the plot can be told apart.
    """
    finished = {cores: run for cores, run in runs.items() if run.stages and run.run_time}
    share = {}
    for run in finished.values():
        for stage, seconds in run.stages.items():
            share[stage] = max(share.get(stage, 0.0), seconds / run.run_time)
    order = [s for s in share if s != UNTIMED]
    kept = {s for s in sorted(order, key=share.get, reverse=True)[:len(STAGE_COLOURS)] if share[s] >= 0.02}
    names = [s for s in order if s in kept]

    data = {}
    for cores, run in finished.items():
        data[cores] = {s: run.stages.get(s, 0.0) for s in names}
        data[cores][OTHER] = sum(v for s, v in run.stages.items() if s not in kept and s != UNTIMED)
        data[cores][UNTIMED] = run.stages.get(UNTIMED, 0.0)
    colours = list(zip(names, STAGE_COLOURS)) + [(OTHER, OTHER_COLOUR), (UNTIMED, GREY)]
    return [(s, c) for s, c in colours if any(d[s] > 0 for d in data.values())], data


def one_off_times(runs, share):
    """
    Return {part: {cores: seconds}} for the parts that a job does once, such as its set-up.

    Only parts that take at least this share of the run time of any run are kept.
    """
    finished = {cores: run for cores, run in runs.items() if run.stages and run.run_time}
    parts = {}
    for stage in dict.fromkeys(stage for run in finished.values() for stage in run.stages):
        times = {cores: run.stages.get(stage, 0.0) for cores, run in finished.items()}
        if stage not in STEP_STAGES and stage != UNTIMED and max(t / finished[c].run_time for c, t in times.items()) >= share:
            parts[stage] = {cores: t for cores, t in times.items() if t > 0}
    return parts


def add_one_off_parts(rows, runs, baseline):
    """Give the large one-off parts the same columns as the steps, so that they get the same plots. Return {part: name}."""
    parts = one_off_times(runs, 0.10)
    for stage, times in parts.items():
        for row in rows:
            seconds = times.get(row["cores"])
            if seconds:
                row[f"{stage}_time"] = seconds
                row[f"{stage}_steps_per_core_hour"] = 3600.0 / (seconds * row["cores"])
                if baseline in times:
                    row[f"{stage}_speedup"] = times[baseline] / seconds
    return {stage: stage for stage in parts}


def work_per_core_hour(rows, runs, steps):
    """
    Return [(part, {cores: how often a core-hour can do it})] for every part of the job.

    The parts are the whole job, each repeated step, and the parts that a job does
    once, such as its set-up, if they take 2% of any run.
    """
    parts = [("Whole job", {r["cores"]: r["jobs_per_core_hour"] for r in rows})]
    for key, name in steps.items():
        if key not in ("diis", "soscf"):        # already part of the SCF iterations
            parts.append((name, {r["cores"]: r.get(f"{key}_steps_per_core_hour") for r in rows}))

    for stage, times in one_off_times(runs, 0.02).items():
        parts.append((stage, {cores: 3600.0 / (t * cores) for cores, t in times.items()}))
    parts = [(name, {c: v for c, v in values.items() if v}) for name, values in parts]
    return [(name, values) for name, values in parts if values]


def time_cost_scores(parts):
    """
    Return [(part, {cores: score})]. The score is 100 for the core count with the lowest time x cost.

    Cost is time x cores, so this compares time^2 x cores. The price of a core-hour cancels out.
    """
    scores = []
    for name, values in parts:
        # values are how often a core-hour can do the part, so time = 3600 / (value x cores)
        time_cost = {cores: (3600.0 / (value * cores)) ** 2 * cores for cores, value in values.items()}
        best = min(time_cost.values())
        scores.append((name, {cores: 100.0 * best / tc for cores, tc in time_cost.items()}))
    return scores


def build_figure(rows, runs, steps, baseline):
    """One row of plots for the whole job, its stages, CPU and memory use, each step, and each large one-off part."""
    once = add_one_off_parts(rows, runs, baseline)
    whole_job = any(r["run_time_s"] for r in rows)
    usage = any(r["cpu_eff"] is not None for r in rows)
    stages, stage_data = group_stages(runs)

    base = next((r for r in rows if r["cores"] == baseline), None)
    # Three columns: time, speedup, and work done per core-hour. Without a run
    # to measure the speedup against, there are only two.
    last = 3 if base else 2

    # What each row of the figure shows
    layout = []
    if whole_job:
        layout.append("job")
    if stage_data:
        layout.append("stages")
    parts = work_per_core_hour(rows, runs, steps)
    if len(rows) > 1:
        layout += ["score", "work"]
    if usage:
        layout.append("usage")
    layout += list(steps) + list(once)
    names = {**steps, **once}

    specs, titles = [], []
    for name in layout:
        if name == "stages":
            specs.append([{"colspan": last}] + [None] * (last - 1))
            titles.append("<b>Where the time went</b> (% of the run time)")
        elif name in ("score", "work"):
            specs.append([{"colspan": last}] + [None] * (last - 1))
            titles.append("<b>Score for time &times; cost</b>, every part (100 is the best core count)" if name == "score"
                          else "<b>Computing done per core-hour</b>, every part (% of the most that part reached)")
        elif name == "usage":
            specs.append([{}, {}] + [None] * (last - 2))
            titles += ["<b>CPU efficiency</b> (%)", "<b>Memory</b>, most used (GB)"]
        else:
            title = "Whole job" if name == "job" else names[name]
            specs.append([{}] * last)
            titles.append(f"<b>{title}</b>, " + ("run time (min)" if name == "job" else "time (s)"))
            if base:
                column = "run_speedup" if name == "job" else f"{name}_speedup"
                reached = any(r.get(column) for r in rows)
                titles.append(f"<b>{title}</b>, speedup" + ("" if reached else f":<br>not reached by the {baseline}-core run"))
            titles.append(f"<b>{title}</b>, " + ("jobs" if name == "job" else "times" if name in once else "steps") + " per core-hour")

    height = 330 * len(layout) + 60
    fig = make_subplots(rows=len(layout), cols=last, specs=specs, subplot_titles=titles,
                        vertical_spacing=min(0.09, 85 / height), horizontal_spacing=0.06)
    max_cores = max(r["cores"] for r in rows)

    def line(row, col, column, scale=1.0, unit="", ideal=None, count=None):
        points = [r for r in rows if r.get(column) is not None]
        if ideal:
            xs = sorted({r["cores"] for r in rows})
            fig.add_trace(go.Scatter(x=xs, y=[ideal(c) for c in xs], mode="lines", hoverinfo="skip", showlegend=False,
                                     line=dict(dash="dot", color="#8a8a8a", width=1.5)), row, col)
        note = lambda r: (f"<br>mean of {r[count]}" if count else "") + ("" if r["finished"] else "<br>run did not finish")
        fig.add_trace(go.Scatter(
            x=[r["cores"] for r in points], y=[r[column] * scale for r in points],
            mode="lines+markers", line=dict(color=BLUE, width=2), showlegend=False,
            marker=dict(size=8, color=[BLUE if r["finished"] else "white" for r in points], line=dict(width=2, color=BLUE)),
            text=[note(r) for r in points],
            hovertemplate="%{x} cores: %{y:.4~g}" + unit + "%{text}<extra></extra>"), row, col)

    for i, name in enumerate(layout, start=1):
        if name == "stages":
            xs = [str(c) for c in stage_data]
            for stage, colour in stages:
                fig.add_trace(go.Bar(
                    x=xs, y=[100.0 * d[stage] / sum(d.values()) for d in stage_data.values()], name=stage, showlegend=True,
                    marker=dict(color=colour, line=dict(color="white", width=1)),
                    customdata=[d[stage] / 60.0 for d in stage_data.values()],
                    hovertemplate="%{x} cores, " + stage + ": %{y:.1f}% (%{customdata:.3~g} min)<extra></extra>"), i, 1)
            fig.update_yaxes(range=[0, 100], row=i, col=1)
            fig.update_xaxes(type="category", title_text="Number of cores", row=i, col=1)
            continue
        if name in ("score", "work"):
            xs = [r["cores"] for r in rows]
            shown = time_cost_scores(parts) if name == "score" else parts
            best = [max(values.values()) for _, values in shown]
            fig.add_trace(go.Heatmap(
                x=[str(c) for c in xs], y=[part for part, _ in parts],
                z=[[100.0 * values[c] / top if c in values else None for c in xs] for (_, values), top in zip(shown, best)],
                customdata=[[values.get(c) for c in xs] for _, values in parts],
                zmin=0, zmax=100, colorscale=SCALE, showscale=False, xgap=2, ygap=2,
                texttemplate="%{z:.0f}" if len(xs) <= 24 else None,
                hovertemplate="%{y}, %{x} cores: " + ("score %{z:.0f}" if name == "score" else "%{z:.0f}% of the best")
                              + "<br>%{customdata:.3~g} per core-hour<extra></extra>"), i, 1)
            fig.update_xaxes(type="category", title_text="Number of cores", row=i, col=1)
            fig.update_yaxes(autorange="reversed", automargin=True, showgrid=False, row=i, col=1)
            continue
        if name == "usage":
            line(i, 1, "cpu_eff", unit=" %")
            line(i, 2, "rss_gb", unit=" GB")
            fig.update_yaxes(range=[0, 105], row=i, col=1)
        else:
            step = name if name != "job" else "run"
            time, scale, unit = (f"{name}_time", 1.0, " s") if name != "job" else ("run_time_s", 1 / 60.0, " min")
            start = base.get(time) if base else None
            line(i, 1, time, scale, unit, count=f"{name}_count" if name in steps else None,
                 ideal=(lambda c, t=start, k=scale: t * k * baseline / c) if start else None)
            if name == "job":
                line(i, last, "jobs_per_core_hour", unit=" jobs per core-hour")
            else:
                line(i, last, f"{name}_steps_per_core_hour", unit=" times per core-hour" if name in once else " steps per core-hour")
            speedups = [r[f"{step}_speedup"] for r in rows if r.get(f"{step}_speedup")]
            if speedups:
                line(i, 2, f"{step}_speedup", unit=" times faster", ideal=lambda c: c / baseline)
                # The ideal line leaves the plot, so that the measured speedups fill it
                fig.update_yaxes(range=[0, 1.25 * max(speedups)], row=i, col=2)
        for col in range(1, 3 if name == "usage" else last + 1):
            fig.update_xaxes(title_text="Number of cores", range=[0, max_cores * 1.05], row=i, col=col)

    fig.update_xaxes(showgrid=False, linecolor=GREY, ticks="outside", tickcolor=GREY)
    fig.update_yaxes(gridcolor="#e7e7e7", zeroline=False)
    fig.update_yaxes(rangemode="tozero", selector=lambda axis: axis.autorange != "reversed")
    for note in fig.layout.annotations[:len(titles)]:
        note.update(font=dict(size=14, color="#191919"))
    top = fig.layout[fig.get_subplot(layout.index("stages") + 1, 1).yaxis.plotly_name].domain[1] if stage_data else 1
    fig.update_layout(
        template="none", barmode="stack", bargap=0.25, showlegend=bool(stage_data), height=height,
        margin=dict(l=60, r=30, t=50, b=60), font=dict(family=FONT, size=12, color="#666666"),
        hoverlabel=dict(bgcolor="white", font=dict(color="#191919", family=FONT)),
        # The key belongs to the stages, so it sits beside them
        legend=dict(x=1.01, xanchor="left", y=top, yanchor="top", traceorder="reversed"),
    )
    return fig


# ------------------------------------------------------------
# HTML page
# ------------------------------------------------------------
PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{name}: {calculation}</title>
<style>
  body {{ margin: 0 auto; padding: 24px; max-width: 1400px; background: #fff; color: #191919;
         font: 15px/1.5 {font}; }}
  h1 {{ font-size: 24px; margin: 0 0 4px; }}
  h2 {{ font-size: 18px; margin: 32px 0 8px; }}
  p, li {{ max-width: 80ch; }}
  .sub {{ color: #666; margin: 0 0 16px; }}
  .scroll {{ overflow-x: auto; }}
  table {{ border-collapse: collapse; font-variant-numeric: tabular-nums; }}
  th, td {{ padding: 5px 12px; text-align: right; border-bottom: 1px solid #e7e7e7; white-space: nowrap; }}
  th {{ color: #666; font-weight: 600; }}
</style>
</head>
<body>
<h1>ORCA benchmark: {calculation}</h1>
<p class="sub">{subtitle}</p>
<ul>
{summary}
</ul>
<div class="scroll">{figure}</div>
<h2>Results</h2>
<div class="scroll"><table>
<thead><tr>{head}</tr></thead>
<tbody>
{body}
</tbody>
</table></div>
<h2>Score for time &times; cost</h2>
<p>Score = 100 &times; min(T&sup2; &times; n) / (T&sup2; &times; n), where T is the time and n is the number of cores. The core count with the lowest time &times; cost gets 100.
Treat scores that are within about 10 of each other as equal.</p>
<div class="scroll"><table>
<thead><tr>{work_head}</tr></thead>
<tbody>
{score_body}
</tbody>
</table></div>
<h2>Computing done per core-hour</h2>
<p>How many times one core-hour can do each part. Higher is better, and only the numbers in the same column can be compared.</p>
<div class="scroll"><table>
<thead><tr>{work_head}</tr></thead>
<tbody>
{work_body}
</tbody>
</table></div>
<h2>Core-hours for each part</h2>
<p>The same numbers the other way up: the core-hours to do each part once. Lower is better.</p>
<div class="scroll"><table>
<thead><tr>{work_head}</tr></thead>
<tbody>
{cost_body}
</tbody>
</table></div>
<h2>How to read this</h2>
<ul>
{notes}
</ul>
</body>
</html>
"""


def plural(n, word):
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def summarise(rows, steps, scores):
    """The core counts that a reader is looking for."""
    lines = []
    whole = dict(scores).get("Whole job", {})
    if len(whole) > 1:
        best = max(whole, key=whole.get)
        close = [str(cores) for cores in sorted(whole) if whole[cores] >= 90 and cores != best]
        run = next(r for r in rows if r["cores"] == best)
        lines.append(f"<b>Best time &times; cost: {plural(best, 'core')}</b>, {run['run_time_s'] / 60:.1f} min and {run['core_hours']:.3g} core-hours"
                     + (f". Within 10% of it: {', '.join(close)}" if close else ""))
    done = [r for r in rows if r["run_time_s"]]
    if len(done) > 1:
        fast, cheap = min(done, key=lambda r: r["run_time_s"]), min(done, key=lambda r: r["core_hours"])
        for name, r in (("Fastest run", fast), ("Fewest core-hours", cheap)):
            lines.append(f"<b>{name}: {plural(r['cores'], 'core')}</b>, {r['run_time_s'] / 60:.1f} min and {r['core_hours']:.3g} core-hours")
    for key in steps:
        if key in ("diis", "soscf"):
            continue                            # already part of the SCF iterations
        timed = [r for r in rows if r.get(f"{key}_time")]
        if len(timed) > 1:
            best = max(timed, key=lambda r: r[f"{key}_steps_per_core_hour"])
            quick = min(timed, key=lambda r: r[f"{key}_time"])
            lines.append(f"{steps[key]}: fastest on {plural(quick['cores'], 'core')} ({quick[f'{key}_time']:.3g} s), "
                         f"most per core-hour on {best['cores']}")
    return lines


def write_html(path, name, rows, runs, reference, baseline):
    steps = step_names(rows, reference)
    fig = build_figure(rows, runs, steps, baseline)
    figure = fig.to_html(full_html=False, include_plotlyjs=True, config={"responsive": True, "displaylogo": False})

    columns = [("Cores", "cores", "{}")]
    if any(r["run_time_s"] for r in rows):
        columns += [("Run time (min)", "run_time_s", None), ("Core-hours", "core_hours", "{:.3g}"), ("Timed (%)", "timed_pct", "{:.0f}")]
    if any(r["cpu_eff"] is not None for r in rows):
        columns += [("CPU efficiency (%)", "cpu_eff", "{:.0f}"), ("Memory (GB)", "rss_gb", "{:.1f}")]
    columns += [(f"{name} (s)", f"{key}_time", "number") for key, name in steps.items() if key not in ("diis", "soscf")]

    parts = work_per_core_hour(rows, runs, steps)
    scores = time_cost_scores(parts)
    number = lambda v: "&ndash;" if v is None else f"{v:,.0f}" if v >= 1000 else f"{v:.3g}"

    def cell(row, column, fmt):
        value = row.get(column)
        if value is None:
            return "did not finish" if column == "run_time_s" else "&ndash;"
        if fmt == "number":
            return number(value)
        return f"{value / 60:.1f}" if fmt is None else fmt.format(value)

    notes = [
        "Dotted lines show ideal scaling, where twice the cores take half the time.",
        "<b>SCF iterations</b> are the DIIS and SOSCF iterations together.",
        "<b>Steps per core-hour</b> is the computing done for each core-hour: 3600 / (mean time of the step in seconds &times; cores). "
        "The highest value uses the allocation best. <b>Jobs per core-hour</b> is the same for the whole job.",
        "<b>The score</b> counts time and cost equally. Cost is run time &times; the cores that ORCA used, so a job that is charged for more, "
        "such as a whole node, scores lower than this. Choose the core count from the whole job.",
        "<b>The chart of computing done per core-hour</b> compares each part against its own best core count (100). "
        "The whole job is what you pay for. The other rows show which parts gain or lose it.",
        f"<b>Speedup</b> is against the {baseline}-core run." if any(r["cores"] == baseline for r in rows)
        else f"There is no speedup, because there is no {baseline}-core run to measure it against.",
        "<b>Set-up</b> is what is left of a part of ORCA after its iterations: starting its processes, integrals, grids and guesses.",
        f"<b>{UNTIMED}</b> is run time that is missing from ORCA's own table of timings.",
    ]
    if steps.get("tddft") == "CIS iteration":
        notes.append("<b>CIS iterations</b> give STEOM the orbitals that it starts from.")
    if "casscf" in steps:
        notes.append("ORCA does not time each CASSCF macro-iteration, so that time is their average, with the CASSCF set-up.")
    if any(not r["finished"] for r in rows):
        notes.append("<b>Hollow points</b> are runs that did not finish. Their times are the mean of the steps they did complete, "
                     "so be careful with a run that completed only a few.")
    if any(run.double_counted > 1 for run in runs.values()):
        notes.append("ORCA counts the energies and gradients of numerical frequencies twice, so that time was taken off <b>Numerical frequencies</b>.")

    finished = sum(r["finished"] for r in rows)
    path.write_text(PAGE.format(
        font=FONT, name=html.escape(name), calculation=html.escape(reference.calculation), figure=figure,
        subtitle=f"Test: {html.escape(name)}. ORCA {html.escape(reference.version or '(unknown version)')}, {plural(len(rows), 'core count')}, {finished} finished",
        summary="\n".join(f"<li>{line}</li>" for line in summarise(rows, steps, scores)),
        head="".join(f"<th>{title}</th>" for title, _, _ in columns),
        body="\n".join("<tr>" + "".join(f"<td>{cell(r, c, f)}</td>" for _, c, f in columns) + "</tr>" for r in rows),
        work_head="<th>Cores</th>" + "".join(f"<th>{part}</th>" for part, _ in parts),
        work_body="\n".join(f"<tr><td>{r['cores']}</td>" + "".join(f"<td>{number(values.get(r['cores']))}</td>" for _, values in parts) + "</tr>"
                            for r in rows),
        score_body="\n".join(f"<tr><td>{r['cores']}</td>" + "".join(f"<td>{values[r['cores']]:.0f}</td>" if r["cores"] in values else "<td>&ndash;</td>" for _, values in scores) + "</tr>"
                             for r in rows),
        cost_body="\n".join(f"<tr><td>{r['cores']}</td>" + "".join(f"<td>{number(1 / values[r['cores']] if r['cores'] in values else None)}</td>" for _, values in parts) + "</tr>"
                            for r in rows),
        notes="\n".join(f"<li>{note}</li>" for note in notes),
    ), encoding="utf-8")


def write_csv(path, rows, runs):
    stages = list(dict.fromkeys(stage for run in runs.values() for stage in run.stages))
    for row in rows:
        for stage in stages:
            seconds = runs[row["cores"]].stages.get(stage)
            row[f"stage_s: {stage}"] = seconds
            row[f"stage_core_hours: {stage}"] = seconds * row["cores"] / 3600.0 if seconds is not None else None
    columns = list(rows[0])[:11] + ["run_speedup"]
    for key in STEPS:
        if any(f"{key}_time" in row for row in rows):
            columns += [f"{key}_{c}" for c in ("count", "time", "std", "speedup", "steps_per_core_hour")]
    columns += [f"stage_s: {stage}" for stage in stages] + [f"stage_core_hours: {stage}" for stage in stages]
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


# ------------------------------------------------------------
# Main driver
# ------------------------------------------------------------
def report_test(root, out, baseline, no_usage):
    """Write the report of one test, and return the path of its page."""
    paths = find_runs(root)
    if not paths:
        raise ReportError(f"No <N>cores/orca.out files in {root}/")

    runs, skipped = {}, []
    for cores, path in tqdm(paths.items(), desc="Reading ORCA outputs"):
        run = parse_orca_output(path)
        if run.steps or run.stages:
            runs[cores] = run
        else:
            skipped.append(f"{path}: no timings in this file")
        if run.processes != cores:
            print(f"⚠️  {path} ran on {run.processes} processes, not {cores}")
    if not runs:
        raise ReportError("None of the ORCA outputs has any timings yet")

    reference = check_same_calculation(runs)
    print(f"🔍 Calculation: {reference.calculation}")
    if len({run.version for run in runs.values()}) > 1:
        print("⚠️  These runs used different versions of ORCA, so their times may not be comparable")

    usage = {} if no_usage else collect_usage(root, runs)
    rows = [make_row(cores, run, usage.get(cores)) for cores, run in runs.items()]
    add_scores(rows)
    if not add_speedups(rows, baseline):
        print(f"⚠️  No {baseline}-core run, so there are no speedups. Choose another with --baseline")

    out.mkdir(parents=True, exist_ok=True)
    page = out / "orca_benchmark_results.html"
    write_html(page, test_name(root), rows, runs, reference, baseline)
    write_csv(out / "results.csv", rows, runs)
    if skipped:
        (out / "skipped.txt").write_text("\n".join(skipped) + "\n")

    best = next((r for r in rows if r["time_cost_score"] == 100.0), None)
    if best and len(rows) > 1:
        print(f"⚖️  Best time x cost: {plural(best['cores'], 'core')}")
    timed = [run.coverage for run in runs.values() if run.coverage is not None]
    if timed:
        low, high = f"{min(timed):.0f}", f"{max(timed):.0f}"
        print(f"⏱️  ORCA's timings account for {low if low == high else f'{low} to {high}'}% of the run time")
    print(f"✅ {plural(len(rows), 'run')} reported, {len(skipped)} skipped. Open {page}")
    return page


def main():
    parser = argparse.ArgumentParser(description="ORCA benchmarking report for any type of calculation. Every test gets its own report.")
    parser.add_argument("--root", nargs="+", metavar="FOLDER",
                        help="the test folders to report (default: ./orca_benchmarking, or every orca_benchmarking folder up to two levels down)")
    parser.add_argument("--out", metavar="FOLDER",
                        help="folder to write to (default: report, beside each orca_benchmarking). Several tests each get their own folder in it")
    parser.add_argument("--baseline", type=int, default=1, metavar="CORES", help="core count that speedups are measured against (default: 1)")
    parser.add_argument("--no-usage", "--no-sacct", dest="no_usage", action="store_true",
                        help="do not ask SLURM or PBS for CPU efficiency and memory")
    args = parser.parse_args()

    tests = find_tests(args.root)
    outs = [report_folder(root, args.out, len(tests) > 1) for root in tests]
    if len({out.resolve() for out in outs}) < len(outs):
        sys.exit("❌ Two of these tests would write to the same report folder. Report them one at a time, each with its own --out")

    failed = 0
    for root, out in zip(tests, outs):
        if len(tests) > 1:
            print(f"\n📁 {test_name(root)}")
        try:
            report_test(root, out, args.baseline, args.no_usage)
        except ReportError as error:
            print(f"❌ {error}")
            failed += 1
    if len(tests) > 1:
        print(f"\n✅ {plural(len(tests) - failed, 'test')} reported separately" + (f", {failed} could not be" if failed else ""))
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
