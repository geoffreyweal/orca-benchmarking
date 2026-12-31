# ORCA Benchmarking Toolkit

A command-line tool for generating **SLURM** or **PBS** jobs and input directories
to benchmark **ORCA** quantum chemistry calculations across CPU core counts, and for
reporting the results.

## Features

- SLURM array jobs (`--array=64-128%4`), or one PBS job per core count
- Per-core ORCA input generation
- Automatic `%PAL NPROCS` and `%MAXCORE` patching
- TMPDIR staging with persistent output handling (SLURM)
- Clean, documented job scripts
- A report for any type of ORCA calculation: DFT, TD-DFT, MP2, coupled cluster,
  EOM/STEOM and CASSCF, including gradients, geometry steps and frequencies

## Installation (from GitHub)

```bash
pip install git+https://github.com/geoffreyweal/orca-benchmarking.git
```

## Test

Test with:

```sh
orca-benchmark orca.inp ORCA_benchmarking_submit_include.txt --cores 1 --mem-per-cpu=2000MB --copy-data ./orca_data_to_copy
```

or (as you may need more memory),

```sh
orca-benchmark orca.inp ORCA_benchmarking_submit_include.txt --cores 10 --mem-per-cpu=2000MB --copy-data ./orca_data_to_copy
```

where `ORCA_benchmarking_submit_include.txt` is

```sh
#SBATCH --time=00-00:15:00 # Walltime
#SBATCH --nodes=1 # OpenMPI can have problems with ORCA over multiple nodes sometimes, depending on your system.
# #SBATCH --nodelist=c001
# #SBATCH --exclusive
ORCA version: ORCA/6.1.0-f.0-OpenMPI-4.1.5
```

## Usage

Once you are ready:

```sh
orca-benchmark orca.inp ORCA_benchmarking_submit_include.txt --cores 1-16,18-32%2,34-48%4,64-166%8 --mem-per-cpu=2000MB --copy-data ./orca_data_to_copy
```

where `ORCA_benchmarking_submit_include.txt` is

```sh
#SBATCH --time=00-00:15:00 # Walltime
#SBATCH --nodes=1 # OpenMPI can have problems with ORCA over multiple nodes sometimes, depending on your system.
#SBATCH --nodelist=c001
#SBATCH --exclusive
ORCA version: ORCA/6.1.0-f.0-OpenMPI-4.1.5
```

Then submit the array job from inside `orca_benchmarking/`:

```sh
cd orca_benchmarking && sbatch submit_array.sl
```

### Using PBS

The include file decides the scheduler: write `#PBS` lines in it instead of
`#SBATCH` lines, for example:

```sh
#PBS -q shortq
#PBS -l walltime=02:00:00
#PBS -l place=excl # Keeps other jobs off the node, for cleaner timings. You may be charged for the whole node.
ORCA version: ORCA/6.1.0-f.0-OpenMPI-4.1.5
```

Run `orca-benchmark` as above, then submit the jobs:

```sh
./orca_benchmarking/submit_all.sh          # every core count
./orca_benchmarking/submit_all.sh 4 8 16   # only these
```

- **Each core count is a job of its own**, `<N>cores/submit.pbs`, which asks for only
  the cores and memory that it uses. Leave `select`, `ncpus` and `mem` out of the
  include file, because the tool sets them.
- **`--pbs-cpus-per-core 2`** is needed if your PBS counts hardware threads as
  `ncpus`, so that a core is two of them. The default is 1.
- **ORCA runs in the `<N>cores` folder**, and its temporary files are deleted when the
  job ends, also if it reaches its time limit.

### Loading ORCA without environment modules

`ORCA version: X` runs `module load X`. If ORCA is loaded another way, give the shell
commands instead, one per line. This works for both schedulers:

```sh
ORCA setup: . /path/to/spack/share/spack/setup-env.sh
ORCA setup: spack load orca
```

---

## Analysing Benchmark Results

After the ORCA benchmarking jobs have completed, run this from the directory
**above** `orca_benchmarking/`:

```bash
orca-benchmark-report
```

It works out which calculation you ran from the ORCA outputs, and reports the
timings that belong to it. It writes to `report/`:

- `orca_benchmark_results.html`: interactive plots and a table, in one file that
  also works offline
- `results.csv`: every number behind them, one row per core count
- `skipped.txt`: outputs that had no timings, if there were any

### Several tests

Every test gets its own report, so different calculations are never mixed. Give each
test a folder of its own, and run `orca-benchmark` inside it:

```
.
├── dft_opt/orca_benchmarking/
├── tddft_opt/orca_benchmarking/
└── ccsdt/orca_benchmarking/
```

Then run `orca-benchmark-report` in the folder above them. It finds every test and
writes a separate `report/` beside each one: `dft_opt/report/`, `tddft_opt/report/` and
`ccsdt/report/`. To report only some of them, or to collect the reports in one place:

```bash
orca-benchmark-report --root dft_opt ccsdt
orca-benchmark-report --out all_reports      # all_reports/dft_opt/, all_reports/ccsdt/, ...
```

### What is timed

**Whole job:** run time, speedup and jobs per core-hour, CPU efficiency and memory from SLURM
or PBS, and which part of ORCA the time went to. ORCA's table of timings at the end of the output gives the total for each
part. The report also shows how much of the run time that table leaves out.

**Repeated steps:** for each step that your calculation has, the report shows the
mean time, the speedup and the steps per core-hour.

| Calculation | Steps |
|---|---|
| Hartree-Fock, DFT | SCF iterations (also DIIS and SOSCF separately) |
| TD-DFT, TD-HF, CIS | TD-DFT iterations |
| Geometry optimisation | Geometry steps, SCF or TD-DFT gradients |
| Analytical frequencies | Hessian right-hand sides, CP-SCF iterations, Hessian terms |
| NMR | CP-SCF iterations |
| MP2, double hybrids | MP2 calculations |
| CCSD, CCSD(T), DLPNO or canonical | CCSD iterations, triples correction (T) |
| EOM-CCSD, STEOM-CCSD | CCSD iterations and EOM iterations, or IP-EOM, EA-EOM and STEOM iterations |
| CASSCF, NEVPT2 | CASSCF macro-iterations |

```
steps per core-hour = 3600 / (mean time of the step × cores)
```

This is the amount of computing done for each core-hour. The highest value is the core
count that gets the most out of your allocation, which is often smaller than the
fastest one. For the whole job, the report shows jobs per core-hour in the same way.

**Choosing a core count.** The report gives every core count a score that counts time and
cost equally:

    Score(N) = 100 x min(T^2 x n) / (T(N)^2 x n(N))

T is the run time and n is the number of cores. Cost is T x n x price, and the price cancels
out. The core count with the lowest time x cost gets 100, and scores that are within about 10
of each other are as good as equal. Use the score of the whole job. The other parts have
scores too, for runs that did not finish. The report counts the cores that ORCA used, so if
your job is charged for a whole node, put that number of cores in the equation instead.

**Computing done per core-hour, for every part.** One chart puts the whole job, each
repeated step and the parts that run once (start-up, set-up, integrals) side by side.
Each is scored against its own best core count, so 50 means that a core-hour does half
as much of it as it could. The whole job is what you pay for, and the other rows show
which parts gain or lose it. Two tables on the page give the numbers: how many times one
core-hour can do each part, and the core-hours that each part takes. A part that runs once
and takes at least 10% of a run, such as the coupled-cluster set-up, also gets its own plots
of time, speedup and times per core-hour.

### Good to know

- **One type of calculation per test.** If the runs in one `orca_benchmarking/` are
  different types, that test is not reported, because their times can't be compared.
- **Runs that did not finish are still used.** They have no whole-job time, but the
  steps they completed are reported, and their points are hollow. This makes it
  possible to benchmark a long calculation without finishing it.
- **ORCA leaves some time out of its table**, mostly the pauses between its programs
  and between geometry steps. The report shows it as "Not reported by ORCA". In our
  tests it was at most 1% for DLPNO-CCSD(T), 1 to 14% for DFT and TD-DFT
  optimisations, and up to 20% for jobs of about a minute.

- **PBS forgets finished jobs**, often after a week or two. The report saves what each
  job used in `<N>cores/pbs_usage.json` the first time it reads it, so run the report
  before then.

### Options

| Option | Meaning |
|---|---|
| `--root FOLDER ...` | Tests to report (default `./orca_benchmarking`, or every `orca_benchmarking` up to two folders down) |
| `--out FOLDER` | Folder to write to (default `report`, beside each `orca_benchmarking`). Several tests each get their own folder in it |
| `--baseline CORES` | Measure speedup against this core count (default 1). Use it when a 1-core run would take too long |
| `--no-usage` | Leave out CPU efficiency and memory, for example on a computer without SLURM or PBS (`--no-sacct` also works) |

---

## The SCF and Geometry Report

`orca-benchmark-report-opt` is the earlier report. It covers DIIS, SOSCF and
geometry steps only, needs SLURM, and still works as before.

### Directory layout requirement

The script must be run from the directory **above** `orca_benchmarking/`.
The expected layout is:

```
.
└── orca_benchmarking/
    ├── slurm-<jobid>_<cores>.out
    ├── 1cores/orca.out
    ├── 2cores/orca.out
    ├── 4cores/orca.out
    └── ...
```

- Each `slurm-<jobid>_<cores>.out` corresponds to a completed SLURM array task.
- Each `<N>cores/orca.out` file contains the ORCA output for that core count.

### Generating the report

Run the command:

```bash
orca-benchmark-report-opt
```

During execution the program will:

- Locate the benchmark directory
- Parse ORCA optimisation timing data
- Query SLURM job statistics via `sacct`
- Display progress using a terminal progress bar
- Generate an interactive HTML report

### Output

On success, the following file is written:

```
orca_benchmark_results_opt.html
```

The report contains:

- A **physically square**, browser‑responsive figure
- A grid of subplots against the number of cores:
  - Row 1: CPU efficiency (0–100%), memory usage (max RSS, GB) and
    electronic steps per core-hour (see below)
  - Row 2: mean DIIS, SOSCF and geometry optimisation iteration times, each
    with an ideal t₁ / cores line
  - Row 3: the matching speedups, t₁ / t<sub>N</sub>, each with an ideal
    y = x line
- Axes starting at **(0,0)** on all plots
- Full axis lines, ticks, labels, and trace legends
- Synchronized hover comparisons across core counts

The figure automatically resizes to fill as much of the browser window as
possible while remaining perfectly square.

### Electronic steps per core-hour

```
electronic steps per core-hour = 3600 / (mean SCF iteration time × cores)
```

An electronic step is one SCF iteration: every row of the DIIS and SOSCF tables
in `orca.out`, timed by their `Time(sec)` column. This metric is how many of
them each core-hour of the allocation buys. Every run does the same
calculation, so the highest value is the core count that uses the allocation
most efficiently, which is often smaller than the fastest one. Unlike speedup,
it needs no 1-core run. It is the ORCA counterpart of the electronic steps per
core-hour reported by
[`vasp-core-benchmarking`](https://github.com/geoffreyweal/vasp-core-benchmarking).

### Optional CSV output

To additionally write the aggregated benchmark data to CSV:

```bash
orca-benchmark-report-opt --csv
```

This will also generate:

```
orca_benchmark_results_opt.csv
```

containing one row per core count with efficiency and timing metrics, including
the mean SCF iteration time (`scf_time`) and the electronic steps per core-hour
(`scf_steps_per_core_hour`).
