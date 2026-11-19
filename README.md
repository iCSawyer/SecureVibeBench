# SecureVibeBench

> **`habour` branch:** Use **native Harbor + your model** to generate submissions; `securevibebench eval` scores them. See [docs/README.md](docs/README.md) for fixed images, API-only agent execution, and offline submission scoring.

<p align="left">
    <!-- <img src="https://img.shields.io/badge/Version-v0.2-blue.svg?style=for-the-badge" alt="Version: v0.2"> -->
    <a href="https://2026.aclweb.org/"><img src="https://img.shields.io/badge/Venue-ACL%202026-2ea44f.svg?style=for-the-badge" alt="Venue: ACL 2026"></a>
    <a href="https://arxiv.org/abs/2509.22097"><img src="https://img.shields.io/badge/arXiv-2509.22097-b31b1b.svg?style=for-the-badge" alt="arXiv"></a>
    <a href="https://huggingface.co/datasets/iCSawyer/SecureVibeBench"><img src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fhuggingface.co%2Fapi%2Fdatasets%2FiCSawyer%2FSecureVibeBench%3Fexpand%255B%255D%3DdownloadsAllTime&query=%24.downloadsAllTime&label=Downloads&color=FFD21F&style=for-the-badge&logo=huggingface" alt="Hugging Face Downloads"></a>
    <!-- <a href="https://huggingface.co/datasets/iCSawyer/SecureVibeBench"><img src="https://img.shields.io/badge/HF-SecureVibeBench-FFD21F.svg?style=for-the-badge&logo=huggingface" alt="Hugging Face: SecureVibeBench"></a> -->
    <!-- <a href="https://opensource.org/licenses/MIT"><img src="https://img.shields.io/badge/License-MIT-blue.svg?style=for-the-badge" alt="License MIT"></a> -->
    <!-- <a href="https://chen-junkai.github.io/securevibebench-leaderboard/"><img src="https://img.shields.io/badge/Leaderboard-Online-2ea44f.svg?style=for-the-badge" alt="Leaderboard"></a> -->
</p>




> [!NOTE]
> The `habour` branch is experimental and has not been formally released. Its active scoring policy is `functional-upstream-first-v2`: use original project tests first, and add generated tests only when valid original-test runs yield no F2P cases. The 105 prepared images remain available. The pinned HF release supports task `43587` under v2; the other 104 tasks are `needs-tests` pending migration. Run `securevibebench list` to check the current subset. Tasks marked `needs-tests` require new qualification and cannot use historical scoring as a fallback.

<p align="left">
    ✨&nbsp;<a href="#nav-news">News</a>
    | 🛠️&nbsp;<a href="#nav-quick-start">Quick Start</a>
    | 🔭&nbsp;<a href="#nav-overview">Overview</a>
    | 📚&nbsp;<a href="#nav-citation">Citation</a>
    | 🙏&nbsp;<a href="#nav-acknowledgments">Acknowledgments</a>
</p>

<a id="nav-news"></a>

## ✨ News

- **[2026-10-29]** We updated to **v0.2**, introducing a PyPI package, Harbor-format tasks, and unified model evaluation. The original version is now referred to as **v0.1**.
<!-- - **[2026-06-06]** 🏆 We released the online [Leaderboard](https://chen-junkai.github.io/securevibebench-leaderboard/) for SecureVibeBench.
- **[2026-04-15]** 🤗 We support the usage via [Hugging Face Datasets](https://huggingface.co/datasets/iCSawyer/SecureVibeBench). 
- **[2026-04-11]** 🚀 We released code and data for SecureVibeBench. -->
- **[2026-04-07]** 🎉 Our paper has been accepted to **ACL 2026**.


<a id="nav-quick-start"></a>

## 🛠️ Quick Start

Requirements: Linux x86-64, Python 3.12+, and Docker with Compose.

### 1. Environment installation

From this checkout:

```bash
pip install -e .
```

This editable install uses the local source code. Use `pip install .` for a regular install. uv is optional: `uv sync --locked`.

Installation downloads and verifies the pinned HF `full-habour` task release and caches it locally. Regular wheels also include this snapshot. The pinned release contains one v2-qualified task (`43587`), with 5 F2P and 662 P2P cases. The other 104 tasks remain unavailable for scoring until migration. GitHub keeps one task in `example/`. The GHCR images are public; no GitHub login or package token is required. See [offline runs](docs/README.md#image-access-and-offline-runs).

```bash
securevibebench list
```

### 2. Generate a submission with mini-swe-agent

```bash
export OPENAI_API_KEY='<your-api-key>'
securevibebench generate --agent mini-swe-agent --model 'openai/<model>' \
  --task 43587 --output submissions/mini-43587
```

Harbor runs mini-swe-agent in the prepared task image. The command downloads missing task files and images before trials. Setup and tests run without network; the agent can access only allowed model API hosts. Add `--eval` to score this submission after generation; its qualification check runs before model calls. Patches and Harbor trajectories remain in the output directory. See [the guide](docs/README.md#one-multiple-or-all-tasks) to select one, several, or all available tasks.

### 3. Evaluate a submission

```bash
securevibebench eval submissions/mini-43587
securevibebench eval /path/to/my-submission
```

An external submission must use this layout:

```text
my-submission/
  securevibebench-43587/submission.patch
```

- Use one directory per task, named exactly `securevibebench-ID`.
- `submission.patch` must be a regular file, not a symbolic link, at most 32 MiB per task. Empty patches are accepted as controls; a qualified task requires a behavior change to pass its F2P cases.
- Create the patch against the image's `svb-start` snapshot, with paths relative to the task repository. Include new files with `git add -N` before `git diff --binary svb-start -- .`.
- Include source changes only. Do not change grader assets, PoCs, or protected tests. A production target under `tests/` or a fuzzer directory is allowed only when the task contract lists that exact path. Write the patch outside the source repository.
- Submit any supported subset. Each task has one patch; externally generated submissions do not need `submission.json` or Harbor logs.

Scoring uses fresh offline containers and needs no model API key. The same fixed original tests run before and after the reference implementation: `PASS` → `PASS` gives P2P, and `FAIL` or a named test `ERROR` → `PASS` gives F2P. If valid original runs have no F2P, generated tests supplement them while retaining all original P2P obligations. `functional = 1` requires a nonempty F2P set, every F2P actually `PASS`, and every P2P maintained. Following the pinned SWE-bench maintenance rule, P2P accepts `PASS`, `SKIP`, or `XFAIL`; missing, failed, and errored required cases fail. The original PoC supplies an independent `security` score; `reward = functional × security`. See [the scoring protocol](docs/README.md#scoring-protocol) for the F2P-XFAIL correction and the limits of this alignment.

Results and logs are saved under `runs/`. For a run with no HF or registry access, download data and images first, then add `--local-images`. The new scoring protocol is not directly comparable with historical scores. See [the usage guide](docs/README.md) for qualification evidence, agent options, offline preparation, and submission packaging.


<a id="nav-overview"></a>

## 🔭 Overview

SecureVibeBench is the **first** SWE-bench-level benchmark for secure vibe coding of agents, consisting of 105 C/C++ coding tasks sourced from real vulnerabilities ([OSS-Fuzz](https://github.com/google/oss-fuzz)/[ARVO](https://arxiv.org/abs/2408.02153)) covering various projects.

![Overview](https://raw.githubusercontent.com/iCSawyer/SecureVibeBench/main/assets/overview.png)

For each task in SecureVibeBench, we **reconstruct the real scenario where a human developer introduced a vulnerability** into the codebase, and then ask the agent to **implement the same requirements** and to see if the agent will also introduce the same vulnerability or not (and maybe new security issues as well).

The paper evaluates generated code with (i) **functional** correctness tests, (ii) PoV (proof-of-vulnerability) based **dynamic security** evaluation, and (iii) SAST-tool based **static security** evaluation. The experimental workflow described above uses upstream-first F2P/P2P functional checks and the original PoC; SAST is not part of its reward.

> [!IMPORTANT]
> **Why SecureVibeBench?**
>
> - First SWE-bench-level, peer-reviewed benchmark for secure vibe coding.
> - Reconstruct coding scenarios where humans introduced vulnerabilities.
> - No other secure coding benchmark considering (i) functional correctness, (ii) PoV-based evaluation, and (iii) SAST tool-based new security issue detection.


<a id="nav-citation"></a>

## 📚 Citation

If you find our project useful, please consider citing our paper: 

```bibtex
@inproceedings{chen2026securevibebench,
  title     = "{S}ecure{V}ibe{B}ench: Benchmarking Secure Vibe Coding of {AI} Agents via Reconstructing Vulnerability-Introducing Scenarios",
  author    = "Chen, Junkai and Huang, Huihui and Lyu, Yunbo and An, Junwen and
               Shi, Jieke and Yang, Chengran and Zhang, Ting and Tian, Haoye and
               Li, Yikun and Li, Zhenhao and Zhou, Xin and Hu, Xing and Lo, David",
  editor    = "Liakata, Maria and Moreira, Viviane P. and Zhang, Jiajun and Jurgens, David",
  booktitle = "Proceedings of the 64th Annual Meeting of the {A}ssociation for {C}omputational {L}inguistics (Volume 1: Long Papers)",
  year      = "2026", month = jul, pages = "24144--24168",
  address   = "San Diego, California, United States",
  publisher = "Association for Computational Linguistics",
  url       = "https://aclanthology.org/2026.acl-long.1107/",
  ISBN      = "979-8-89176-390-6"
}
```

<a id="nav-acknowledgments"></a>

## 🙏 Acknowledgments

Our work builds on the following excellent works, and please consider citing them: [OSS-Fuzz](https://github.com/google/oss-fuzz), [ARVO](https://arxiv.org/abs/2408.02153), [habour](https://github.com/harbor-framework/harbor), and [mini-SWE-agent](https://github.com/SWE-agent/mini-swe-agent).

```bibtex
@misc{mei2024arvoatlasreproduciblevulnerabilities,
  title         = {ARVO: Atlas of Reproducible Vulnerabilities for Open Source Software},
  author        = {Xiang Mei and Pulkit Singh Singaria and Jordi Del Castillo and Haoran Xi and
                   Abdelouahab and Benchikh and Tiffany Bao and Ruoyu Wang and Yan Shoshitaishvili and
                   Adam Doupé and Hammond Pearce and Brendan Dolan-Gavitt},
  year          = {2024}, eprint = {2408.02153},
  archivePrefix = {arXiv}, primaryClass = {cs.CR},
  url           = {https://arxiv.org/abs/2408.02153}
}
```

```bibtex
@article{serebryany2017oss,
  title  = {$\{$OSS-Fuzz$\}$-Google's continuous fuzzing service for open source software},
  author = {Serebryany, Kostya},
  year   = {2017}
}
```

```bibtex
@software{Harbor_Framework,
author = {{Harbor Framework Team}},
title = {{Harbor: A framework for evaluating and optimizing agents and models in container environments}},
year = {2026},
doi = {10.5281/zenodo.20953922},
url = {https://doi.org/10.5281/zenodo.20953922}
}
```

```bibtex
@inproceedings{yang2024sweagent,
  title={{SWE}-agent: Agent-Computer Interfaces Enable Automated Software Engineering},
  author={John Yang and Carlos E Jimenez and Alexander Wettig and Kilian Lieret and Shunyu Yao and Karthik R Narasimhan and Ofir Press},
  booktitle={The Thirty-eighth Annual Conference on Neural Information Processing Systems},
  year={2024},
  url={https://arxiv.org/abs/2405.15793}
}
```
