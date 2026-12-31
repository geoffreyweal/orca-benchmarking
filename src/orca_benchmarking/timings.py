# ============================================================
# Read an ORCA output file: which calculation it is, and where
# its time went
#
# Two kinds of timing are collected:
#   * stages: the total time of each part of the job (SCF, TD-DFT,
#     coupled cluster, ...). Together they should add up to the run
#     time, so the report can show how much of a job is timed.
#   * steps: the time of each repeat of something that ORCA repeats
#     (an SCF iteration, a CCSD iteration, a geometry step, ...).
#     Every run of a benchmark repeats the same steps, so their mean
#     time can be compared between core counts, even if a run was
#     stopped before it finished.
# ============================================================

import re
from dataclasses import dataclass, field

NUM = r"([0-9]+(?:\.[0-9]+)?)"

# ------------------------------------------------------------
# Steps, in the order that the report shows them
# ------------------------------------------------------------
STEPS = {
    "scf": "SCF iteration",
    "diis": "DIIS iteration",
    "soscf": "SOSCF iteration",
    "geom": "Geometry step",
    "gradient": "SCF gradient",
    "tddft": "TD-DFT iteration",
    "tddft_gradient": "TD-DFT gradient",
    "hessian_rhs": "Hessian right-hand sides",
    "cpscf": "CP-SCF iteration",
    "hessian": "Hessian terms",
    "mp2": "MP2 calculation",
    "casscf": "CASSCF macro-iteration",
    "ccsd": "CCSD iteration",
    "triples": "Triples correction (T)",
    "eom": "EOM-CCSD iteration",
    "ip": "IP-EOM iteration",
    "ea": "EA-EOM iteration",
    "steom": "STEOM iteration",
}

# Names in ORCA's "Timings for individual modules" table -> stage in the report.
# A module that is not listed here keeps ORCA's own name.
MODULES = {
    "Startup calculation": "Start-up",
    "SCF iterations": "SCF",
    "SCF Gradient evaluation": "SCF gradient",
    "SCF Response": "SCF response (CP-SCF)",
    "CIS Response": "TD-DFT response",
    "CIS module": "TD-DFT",
    "MDCI module": "Coupled cluster",
    "MP2 module": "MP2",
    "CASSCF iterations": "CASSCF",
    "Property integrals": "Property integrals",
    "Property calculations": "Properties",
    "Geometry relaxation": "Geometry update",
    "Numerical frequency calculation": "Numerical frequencies",
}
UNTIMED = "Not reported by ORCA"

# ------------------------------------------------------------
# Lines that show which calculation ORCA is running
# ------------------------------------------------------------
MARKERS = [
    ("dft", re.compile(r"^\s*Density Functional\s+Method\s+\.\.\.\.\s+DFT")),
    ("casscf", re.compile(r"^\s*Hartree-Fock type\s+HFTyp\s+\.\.\.\.\s+CASSCF")),
    ("opt", re.compile(r"\*\s+Geometry Optimization Run\s+\*|GEOMETRY OPTIMIZATION CYCLE")),
    ("tda", re.compile(r"^\s*Tamm-Dancoff approximation\s+\.\.\.\s+operative")),
    ("tddft", re.compile(r"^\s*ORCA (?:TD-DFT|TD-HF|CIS|RPA)\S* CALCULATION")),
    ("dlpno", re.compile(r"^\s*DLPNO SETTINGS|^\s*TIMINGS FOR DLPNO-MP2")),
    ("triples", re.compile(r"^\s*Perturbative triple excitations\s+\.\.\.\s+ON")),
    ("t1", re.compile(r"^\s*Parameters used in iterative triples")),
    ("mp2", re.compile(r"^\s*ORCA\s+MP2\s*$")),
    ("ri_mp2", re.compile(r"^\s*RI-MP2 ")),
    ("nevpt2", re.compile(r"NEVPT2 TOTAL ENERGIES|<\s*NEVPT2\s*>")),
    ("nmr", re.compile(r"^\s*CHEMICAL SHIELDINGS|NMR shielding tensor")),
    ("numfreq", re.compile(r"^\s*ORCA NUMERICAL FREQUENCIES")),
    ("freq", re.compile(r"^\s*VIBRATIONAL FREQUENCIES")),
]
# The same, for keywords on the "!" lines of the input
INPUT_KEYWORDS = {
    "opt": r"OPT(TS|H)?$",
    "freq": r"^(AN)?FREQ$",
    "numfreq": r"^NUMFREQ$",
    "nmr": r"^NMR$",
    "dlpno": r"DLPNO",
    "triples": r"\(T1?\)",
    "t1": r"\(T1\)",
    "mp2": r"MP2$",
    "ri_mp2": r"^RI-MP2$",
    "nevpt2": r"NEVPT2",
}
TREATMENT_RE = re.compile(r"^\s*Correlation treatment\s+\.\.\.\s+(\S+)")
EOM_TYPE_RE = re.compile(r"^\s*EOM type\s+\.\.\.\s+(\S+)")

# ------------------------------------------------------------
# Lines that hold a time
# ------------------------------------------------------------
# DIIS / SOSCF row: starts with the iteration number, ends with Time(sec)
SCF_ROW_RE = re.compile(rf"^\s*\d+\s.*\s{NUM}\s*$")
# CCSD row: iteration, E(tot), E(Corr), Delta-E, Residual, Time
CCSD_ROW_RE = re.compile(rf"^\s*\d+(?:\s+-?\d+\.\d+){{4}}\s+{NUM}\s*$")
# EOM row: iteration, Delta-E, Residual, Time
EOM_ROW_RE = re.compile(rf"^\s*\d+(?:\s+-?\d+\.\d+){{2}}\s+{NUM}\s*$")
CPSCF_RE = re.compile(rf"^\s*ITERATION\s+\d+:\s+\|\|err\|\|_max\s*=\s*\S+\s+\(\s*{NUM} sec")
SINGLE_LINES = [
    ("geom", re.compile(rf"^Time for complete geometry iter\s*:\s*{NUM}")),
    ("gradient", re.compile(rf"^Total SCF gradient time\s+\.\.\.\.\s+{NUM} sec")),
    ("tddft", re.compile(rf"^\s*Time for iteration\s+:\s+TOTAL=\s*{NUM}")),
    ("hessian_rhs", re.compile(rf"^\s*=> Total time for right hand sides\s*=\s*{NUM}\s*sec")),
    ("tddft_gradient", re.compile(rf"^Total TD-DFT gradient time\s+\.\.\.\.\s+{NUM} sec")),
]
# The Hessian is printed term by term. The second start line, and the terms that begin with
# "Contribution" or with nothing, belong to TD-DFT
HESSIAN_START_RE = re.compile(r"^SCF Hessian\s+\.\.\.\s+YES|^Occupied/Occupied SCF contributions to the Hessian")
HESSIAN_TERM_RE = re.compile(rf"^\s*(?:=> .*(?:Hessian|contributions).*|Contribution from .*)?\.\.\. done \(\s*{NUM} sec\)")
SOLVE_RE = re.compile(rf"^Total time for solving the \S+ problem:\s*{NUM}\s*sec")
TRIPLES_RE = re.compile(rf"^(Total Time for computing \(T\)|Total time of overall \(T\))\s+\.\.\.\s+{NUM} sec")
EOM_DONE_RE = re.compile(rf"^\s*EOM(?:IP|EA)-CCSD done in \(\s*{NUM}\)")
EOM_TOTAL_RE = re.compile(rf"^Total Time for computing EOM-CCSD\s+\.\.\.\s+{NUM} sec")
MP2_START_RE = re.compile(r"^\s*ORCA\s+MP2\s*$")
MP2_TOTAL_RE = re.compile(rf"^Total time\s*:?\s+{NUM} sec")
MODULE_RE = re.compile(rf"^(\S.*?)\s+\.\.\.\s+{NUM} sec \(=")
RUN_TIME_RE = re.compile(r"^TOTAL RUN TIME: (\d+) days (\d+) hours (\d+) minutes (\d+) seconds (\d+) msec")
VERSION_RE = re.compile(r"^\s*Program Version\s+(\S+)")
PROCS_RE = re.compile(r"Program running with (\d+) parallel MPI-processes")

INPUT_LINE_RE = re.compile(r"^\|\s*\d+>(.*)$")

EOM_STEPS = {"IP-EOM": "ip", "EA-EOM": "ea", "STEOM": "steom"}      # any other EOM type -> "eom"


@dataclass
class OrcaRun:
    """What one ORCA output file says about its calculation and its timings."""

    flags: set = field(default_factory=set)
    treatment: str = ""                             # CCSD, CISD, QCISD, ...
    eom: list = field(default_factory=list)         # EOM types, in the order that they ran
    version: str = ""
    processes: int = 1
    finished: bool = False                          # ORCA terminated normally
    run_time: float = None                          # s, only known once ORCA has finished
    steps: dict = field(default_factory=dict)       # step -> list of times (s)
    stages: dict = field(default_factory=dict)      # stage -> total time (s)
    double_counted: float = 0.0                     # s that ORCA put in more than one module

    @property
    def coverage(self):
        """Percentage of the run time that ORCA's own timings account for."""
        if not self.run_time or not self.stages:
            return None
        return 100.0 * (1.0 - self.stages.get(UNTIMED, 0.0) / self.run_time)

    # --------------------------------------------------------
    # Type of calculation
    # --------------------------------------------------------
    @property
    def method(self):
        f, dlpno = self.flags, "DLPNO-" if "dlpno" in self.flags else ""
        if self.treatment:
            if "STEOM" in self.eom:
                return f"{dlpno}STEOM-{self.treatment}"
            if self.eom:
                kind = "" if "EE-EOM" in self.eom else "/".join(e.split("-")[0] for e in self.eom) + "-"
                return f"{kind}EOM-{dlpno}{self.treatment}"
            return dlpno + self.treatment + (("(T1)" if "t1" in f else "(T)") if "triples" in f else "")
        if "casscf" in f:
            return "CASSCF/NEVPT2" if "nevpt2" in f else "CASSCF"
        excited = ("/TDA" if "tda" in f else "") if "tddft" in f else None
        if "dft" in f:
            kind = "DFT" if excited is None else "TD-DFT" + excited
            return f"double-hybrid {kind}" if "mp2" in f else kind
        if "mp2" in f:
            return (dlpno or ("RI-" if "ri_mp2" in f else "")) + "MP2"
        if excited is not None:
            return "CIS" if "tda" in f else "TD-HF"
        return "Hartree-Fock"

    @property
    def task(self):
        f = self.flags
        parts = ["geometry optimisation"] if "opt" in f else []
        if "numfreq" in f:
            parts.append("numerical frequencies")
        elif "freq" in f:
            parts.append("analytical frequencies")
        if "nmr" in f:
            parts.append("NMR")
        return " + ".join(parts) or "single point"

    @property
    def calculation(self):
        return f"{self.method}, {self.task}"


def parse_orca_output(path):
    """Read one ORCA output file and return an OrcaRun."""
    run = OrcaRun()
    steps = {key: [] for key in STEPS}
    modules = {}
    solve = 0.0                 # s spent on solving the TD-DFT equations
    triples = {}                # ORCA prints (T) twice: details first, then the total
    eom_done = 0.0              # s in IP-EOM and EA-EOM, printed as each one ends
    eom_total = 0.0             # s in all of EOM-CCSD, printed at the end
    table = None                # the table that the current line is in
    in_input = in_modules = in_mp2 = in_hessian = False
    macro_iterations = 0
    input_text = []

    with open(path, errors="replace") as f:
        for line in f:
            # The input is repeated in the output: do not read timings or markers from it
            if in_input:
                in_input = "****END OF INPUT****" not in line
                m = INPUT_LINE_RE.match(line)
                if m:
                    input_text.append(m.group(1).split("#")[0].upper())
                continue
            if line.strip() == "INPUT FILE":
                in_input = True
                continue

            stripped = line.strip()

            # ---------------- Final table and run time ----------------
            if stripped.startswith("Timings for individual modules"):
                in_modules = True
                continue
            if in_modules:
                m = MODULE_RE.match(line)
                if m and m.group(1) != "Sum of individual times":
                    modules[m.group(1)] = modules.get(m.group(1), 0.0) + float(m.group(2))
                    continue
            if "ORCA TERMINATED NORMALLY" in line:
                run.finished = True
                continue
            m = RUN_TIME_RE.match(line)
            if m:
                d, h, mi, s, ms = map(int, m.groups())
                run.run_time = 86400 * d + 3600 * h + 60 * mi + s + ms / 1000.0
                continue

            # ---------------- Tables with one row per iteration ----------------
            if "D-I-I-S" in line and "---" in line:
                table = "diis"
                continue
            if "S-O-S-C-F" in line and "---" in line:
                table = "soscf"
                continue
            if stripped.startswith("Iter ") and stripped.endswith("Time"):
                if "E(tot)" in line:
                    table = "ccsd"
                elif "Residual" in line:
                    table = EOM_STEPS.get(run.eom[-1] if run.eom else "", "eom")
                continue
            if table:
                if not stripped:
                    table = None
                    continue
                row = {"diis": SCF_ROW_RE, "soscf": SCF_ROW_RE, "ccsd": CCSD_ROW_RE}.get(table, EOM_ROW_RE)
                m = row.match(line)
                if m:
                    steps[table].append(float(m.group(1)))
                    if table in ("diis", "soscf"):
                        steps["scf"].append(float(m.group(1)))
                    continue

            # ---------------- Single lines with a time ----------------
            m = CPSCF_RE.match(line)
            if m:
                steps["cpscf"].append(float(m.group(1)))
                continue
            for key, regex in SINGLE_LINES:
                m = regex.match(line)
                if m:
                    steps[key].append(float(m.group(1)))
                    break
            if HESSIAN_START_RE.match(line):
                in_hessian = True
                steps["hessian"].append(0.0)
                continue
            if line.startswith("Maximum memory used"):      # the end of each ORCA program
                in_hessian = False
            m = HESSIAN_TERM_RE.match(line)
            if m and in_hessian:
                steps["hessian"][-1] += float(m.group(1))
                continue
            m = SOLVE_RE.match(line)
            if m:
                solve += float(m.group(1))
                continue
            m = TRIPLES_RE.match(line)
            if m:
                triples.setdefault(m.group(1), []).append(float(m.group(2)))
                continue
            m = EOM_DONE_RE.match(line)
            if m:
                eom_done += float(m.group(1))
                continue
            m = EOM_TOTAL_RE.match(line)
            if m:
                eom_total += float(m.group(1))
                continue
            if in_mp2:
                m = MP2_TOTAL_RE.match(line)
                if m:
                    steps["mp2"].append(float(m.group(1)))
                    in_mp2 = False
                    continue
            if stripped.startswith("MACRO-ITERATION"):
                macro_iterations += 1
                continue

            # ---------------- Which calculation is this? ----------------
            for flag, regex in MARKERS:
                if flag not in run.flags and regex.search(line):
                    run.flags.add(flag)
            if MP2_START_RE.match(line):
                in_mp2 = True
            m = TREATMENT_RE.match(line)
            if m:
                run.treatment = m.group(1)
            m = EOM_TYPE_RE.match(line)
            if m and m.group(1) not in run.eom:
                run.eom.append(m.group(1))
            m = VERSION_RE.match(line)
            if m:
                run.version = m.group(1)
            m = PROCS_RE.search(line)
            if m:
                run.processes = int(m.group(1))

    # The total includes the preparation of the triples, so it is preferred
    steps["triples"] = triples.get("Total Time for computing (T)") or triples.get("Total time of overall (T)") or []
    # ORCA does not time each macro-iteration, so this is their average, with the set-up
    if macro_iterations and "CASSCF iterations" in modules:
        steps["casscf"] = [modules["CASSCF iterations"] / macro_iterations]

    read_input(run, input_text)
    run.steps = {key: times for key, times in steps.items() if times}
    run.stages = split_stages(run, modules, solve, eom_done or eom_total)
    return run


def read_input(run, lines):
    """
    Add what the input asks for to what ORCA has already run.

    A run that was stopped early has not reached all of its calculation yet
    (the frequencies after an optimisation, for example), and it must not be
    taken for a different calculation from the runs that finished.
    """
    keywords = [k for line in lines if line.strip().startswith("!") for k in line.replace("!", " ").split()]
    text = "\n".join(lines)
    has = lambda pattern: any(re.search(pattern, k) for k in keywords)

    for flag, pattern in INPUT_KEYWORDS.items():
        if has(pattern):
            run.flags.add(flag)
    if not run.treatment:
        m = next((m for m in (re.search(r"QCISD|CCSD|CISD", k) for k in keywords) if m), None)
        run.treatment = m.group(0) if m else ""
    if has(r"STEOM") and "STEOM" not in run.eom:
        run.eom.append("STEOM")
    if re.search(r"^\s*%(TDDFT|CIS)\b", text, re.M) and "tddft" not in run.flags:
        run.flags.add("tddft")
        if not re.search(r"\bTDA\s+FALSE", text):     # ORCA uses TDA unless the input turns it off
            run.flags.add("tda")


def split_stages(run, modules, solve, eom_done):
    """
    Turn ORCA's module table into the stages of the report.

    The table is complete but coarse, so the large modules are divided with the
    timings that ORCA prints while they run. What is left of a module after that
    is its set-up: integrals, guess, grids and starting its MPI processes.
    """
    if not modules:
        return {}                       # ORCA only writes the table at the end of a job

    total = lambda key: sum(run.steps.get(key, []))
    stages = {}

    def divide(module, rest, parts):
        left = modules[module]
        for name, seconds in parts:
            seconds = min(seconds, left)
            if seconds > 0:
                stages[name] = stages.get(name, 0.0) + seconds
                left -= seconds
        stages[rest] = stages.get(rest, 0.0) + left

    for module, seconds in modules.items():
        if module == "SCF iterations":
            divide(module, "SCF set-up", [("SCF iterations", total("scf"))])
        elif module == "CIS module":
            # STEOM uses CIS as its starting point
            name = "CIS for STEOM" if run.treatment else "TD-DFT"
            divide(module, f"{name} set-up", [(f"{name} iterations", solve), (f"{name} gradient", total("tddft_gradient"))])
        elif module == "MDCI module":
            divide(module, "Coupled-cluster set-up", [
                ("CCSD iterations", total("ccsd")), ("Triples correction (T)", total("triples")),
                ("EOM" if "STEOM" not in run.eom else "IP-EOM + EA-EOM", eom_done), ("STEOM iterations", total("steom"))])
        elif module == "Property integrals":
            divide(module, MODULES[module], [("Hessian right-hand sides", total("hessian_rhs"))])
        elif module == "Property calculations":
            divide(module, MODULES[module], [("Hessian terms", total("hessian"))])
        else:
            name = MODULES.get(module, module)
            stages[name] = stages.get(name, 0.0) + seconds

    if run.run_time:
        rest = run.run_time - sum(stages.values())
        if rest < 0:
            # Numerical frequencies run the other modules again, and ORCA counts that time in both
            run.double_counted = -rest
            name = MODULES["Numerical frequency calculation"]
            if name in stages:
                stages[name] = max(0.0, stages[name] + rest)
        stages[UNTIMED] = max(0.0, run.run_time - sum(stages.values()))
    return stages
