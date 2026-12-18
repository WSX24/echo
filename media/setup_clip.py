"""Download the pinned model explicitly. Inference remains offline."""
from .semantic import ROOT, _load

if __name__ == "__main__":
    from huggingface_hub import snapshot_download

    snapshot_download(
        "OFA-Sys/chinese-clip-vit-base-patch16",
        revision="36e679e65c2a2fead755ae21162091293ad37834",
        allow_patterns=["pytorch_model.bin", "vocab.txt", "config.json", "preprocessor_config.json"],
        local_dir=ROOT,
    )
    _load()
    print("已验证并加载中文图文模型", ROOT)
