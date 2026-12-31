# ============================================================
# PBS support: one job script per core count, and the CPU time
# and memory that each job used
#
# Every core count is a job of its own, so each one asks for (and
# is charged for) only the cores that it uses.
# ============================================================

import json
import os
import re
import shutil
import subprocess

JOB_ID_FILE = "pbs_jobid"           # written by the job, read by the report
USAGE_FILE = "pbs_usage.json"       # written by the report, because PBS forgets old jobs

# Resources that depend on the core count, so they are not taken from the include file
OWN_DIRECTIVES = re.compile(r"^#PBS\s+(-J|-N|-l\s*(select|ncpus|mem|mpiprocs|nodes)\b)")

JOB_SCRIPT = r"""#!/bin/bash
# ============================================================
# ORCA CPU benchmarking job: {cores} core(s)
# Written by orca-benchmark. Submit it from its own folder.
# ============================================================
#PBS -N orca_{cores}cores
#PBS -j oe
#PBS -l select=1:ncpus={ncpus}:mpiprocs={cores}:ompthreads=1:mem={mem_mb}mb
{directives}

cd "$PBS_O_WORKDIR" || exit 1
echo "$PBS_JOBID" > {job_id_file}

# ------------------------------------------------------------
# 1) LOAD ORCA
# ------------------------------------------------------------
{setup}

# ------------------------------------------------------------
# 2) DELETE ORCA'S TEMPORARY FILES WHEN THE JOB ENDS
# This also happens if PBS stops the job at its time limit.
# ------------------------------------------------------------
cleanup() {{
    trap '' TERM
    rm -f orca*.tmp orca*.tmp.* orca*.bas[0-9]*
}}
trap cleanup EXIT
trap 'kill "$orca_pid" 2>/dev/null; wait; exit 143' TERM

# ------------------------------------------------------------
# 3) RUN ORCA
# ORCA needs its full path to run in parallel.
# ------------------------------------------------------------
"$(command -v orca)" orca.inp > orca.out &
orca_pid=$!
wait "$orca_pid"
"""

SUBMIT_SCRIPT = r"""#!/bin/bash
# ============================================================
# Submit every benchmark job. Written by orca-benchmark.
# To submit only some of them: ./submit_all.sh 4 8 16
# ============================================================
cd "$(dirname "$0")" || exit 1
command -v qsub > /dev/null || PATH=$PATH:/opt/pbs/bin

for cores in ${{@:-{cores}}}; do
    (cd "${{cores}}cores" && echo "$cores core(s): $(qsub submit.pbs)")
done
"""


def find_command(name):
    """Return the path of a PBS command. It is not always on the PATH."""
    return shutil.which(name) or shutil.which(name, path="/opt/pbs/bin")


# ------------------------------------------------------------
# Create the job scripts
# ------------------------------------------------------------
def create_pbs_scripts(bench_root, core_list, directives, setup_lines, mem_per_cpu_mb, cpus_per_core):
    """Write <N>cores/submit.pbs for every core count, and submit_all.sh to submit them."""
    kept = [line for line in directives if not OWN_DIRECTIVES.match(line)]
    for line in directives:
        if line not in kept:
            print(f"⚠️  Ignored, because it depends on the core count: {line}")

    for cores in core_list:
        with open(os.path.join(bench_root, f"{cores}cores", "submit.pbs"), "w") as f:
            f.write(JOB_SCRIPT.format(
                cores=cores, ncpus=cores * cpus_per_core, mem_mb=cores * mem_per_cpu_mb,
                directives="\n".join(kept), setup="\n".join(setup_lines), job_id_file=JOB_ID_FILE))

    path = os.path.join(bench_root, "submit_all.sh")
    with open(path, "w") as f:
        f.write(SUBMIT_SCRIPT.format(cores=" ".join(str(c) for c in core_list)))
    os.chmod(path, 0o755)
    return path


# ------------------------------------------------------------
# Read what a job used
# ------------------------------------------------------------
def to_seconds(text):
    """Convert [[HH:]MM:]SS to seconds."""
    seconds = 0
    for part in text.split(":"):
        seconds = 60 * seconds + int(part)
    return float(seconds)


def to_gb(text):
    """Convert a PBS size, such as 22473140kb, to GB."""
    number, unit = re.fullmatch(r"(\d+)([kmgt]?)b?", text.lower()).groups()
    return int(number) * 1024.0 ** ("kmgt".index(unit) + 1 if unit else 0) / 1024.0 ** 3


def parse_qstat(text):
    """Return (elapsed s, CPU s, memory GB, finished) from the output of qstat -x -f."""
    values = dict(re.findall(r"^\s*(resources_used\.\w+|job_state) = (\S+)", text, re.M))
    return (to_seconds(values["resources_used.walltime"]), to_seconds(values["resources_used.cput"]),
            to_gb(values["resources_used.mem"]), values["job_state"] == "F")


def pbs_usage(run_dir):
    """
    Return (elapsed s, CPU s, memory GB) of the PBS job that ran in run_dir.

    The values of a finished job are saved beside its output, because PBS only
    remembers finished jobs for a limited time (often a week or two).
    """
    with open(os.path.join(run_dir, JOB_ID_FILE)) as f:
        job_id = f.read().strip()

    saved = os.path.join(run_dir, USAGE_FILE)
    if os.path.isfile(saved):
        with open(saved) as f:
            usage = json.load(f)
        if usage["job_id"] == job_id:
            return usage["elapsed_s"], usage["cpu_s"], usage["memory_gb"]

    qstat = find_command("qstat")
    if not qstat:
        raise OSError("qstat was not found")
    result = subprocess.run([qstat, "-x", "-f", job_id], capture_output=True, text=True)
    if result.returncode != 0:
        raise ValueError(f"PBS has no record of job {job_id}: {result.stderr.strip()}")
    try:
        elapsed, cpu, memory, finished = parse_qstat(result.stdout)
    except KeyError:
        raise ValueError(f"job {job_id} has not used any resources yet")

    if finished:
        with open(saved, "w") as f:
            json.dump({"job_id": job_id, "elapsed_s": elapsed, "cpu_s": cpu, "memory_gb": memory}, f, indent=1)
    return elapsed, cpu, memory
