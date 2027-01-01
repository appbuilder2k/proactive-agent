"""Fine-tune Qwen2.5-1.5B-Instruct into proactive-1.5b using Unsloth QLoRA and export GGUF.

Run on Google Colab (T4) or RunPod:
    pip install unsloth datasets trl
    python training/generate_dataset.py --out training/proactive_dataset.jsonl --repeat 50
    python training/train_qlora.py --dataset training/proactive_dataset.jsonl
"""

from __future__ import annotations

import argparse


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-model", default="Qwen/Qwen2.5-1.5B-Instruct")
    parser.add_argument("--dataset", default="training/proactive_dataset.jsonl")
    parser.add_argument("--output-dir", default="training/proactive-1.5b-lora")
    parser.add_argument("--epochs", type=int, default=3)
    parser.add_argument("--export-gguf", action="store_true")
    args = parser.parse_args()

    from datasets import load_dataset
    from trl import SFTConfig, SFTTrainer
    from unsloth import FastLanguageModel

    model, tokenizer = FastLanguageModel.from_pretrained(
        model_name=args.base_model,
        max_seq_length=1024,
        load_in_4bit=True,
    )
    model = FastLanguageModel.get_peft_model(
        model,
        r=16,
        target_modules=[
            "q_proj",
            "k_proj",
            "v_proj",
            "o_proj",
            "gate_proj",
            "up_proj",
            "down_proj",
        ],
        lora_alpha=16,
        lora_dropout=0,
        bias="none",
    )

    ds = load_dataset("json", data_files=args.dataset, split="train")

    def _format(example):
        return {
            "text": tokenizer.apply_chat_template(
                example["messages"], tokenize=False, add_generation_prompt=False
            )
        }

    ds = ds.map(_format)
    trainer = SFTTrainer(
        model=model,
        tokenizer=tokenizer,
        train_dataset=ds,
        dataset_text_field="text",
        args=SFTConfig(
            output_dir=args.output_dir,
            per_device_train_batch_size=4,
            gradient_accumulation_steps=4,
            num_train_epochs=args.epochs,
            learning_rate=2e-4,
            logging_steps=10,
            save_strategy="epoch",
        ),
    )
    trainer.train()
    model.save_pretrained(args.output_dir)
    tokenizer.save_pretrained(args.output_dir)

    if args.export_gguf:
        model.save_pretrained_gguf(
            "training/proactive-1.5b-gguf",
            tokenizer,
            quantization_method="q4_k_m",
        )


if __name__ == "__main__":
    main()
