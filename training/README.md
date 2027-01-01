# Training `proactive-1.5b` (Time-Aware Living Model)

Train your own 1.5B open-weights model that natively understands `<|idle:...|>` state tokens, `<|SILENT|>` suppression, semantic security (no brittle regexes), and simple chit-chat:

## 1. Quick Start (Ollama — Zero GPU Training Needed)

Create a local `proactive-1.5b` Ollama model immediately using the included `Modelfile`:

```bash
ollama create proactive-1.5b -f training/Modelfile
proactive-agent run-model --model proactive-1.5b
```

## 2. Fine-Tune with QLoRA (Google Colab T4 / RunPod, ~20 mins)

```bash
pip install unsloth datasets trl
python training/generate_dataset.py --out training/proactive_dataset.jsonl --repeat 50
python training/train_qlora.py --dataset training/proactive_dataset.jsonl --export-gguf
```
