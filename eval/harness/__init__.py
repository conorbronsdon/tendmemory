"""The correction-eval harness and the attack-suite runner.

    python eval/harness/run.py      the correction eval, offline with recorded answers
    python eval/harness/attacks.py  the attack suite against the kernel

Both read eval/manifest.yaml. Neither calls a model API: model-backed arms go
through an AgentDriver, and the only drivers shipped are a stub that refuses
to run and a ScriptedDriver that replays recorded answers. See eval/README.md,
"The harness".
"""
