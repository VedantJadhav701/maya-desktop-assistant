"""Caramel-2: text to speech with PyTorch (CUDA). Ported from the MLX original, which is in git history."""

import argparse
import json
import math
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

import numpy as np
import pyloudnorm as pyln
import soundfile as sf
import torch
import torch.nn as nn
import torch.nn.functional as F
from safetensors import safe_open
from scipy import ndimage, signal
from tokenizers import Tokenizer

ROOT = Path(__file__).resolve().parent
WEIGHTS = ROOT if (ROOT / "model.safetensors").exists() else ROOT / "weights"
OUT_DIR = ROOT / "generations"
DEVICE = torch.device("cuda" if torch.cuda.is_available() else "cpu")
DTYPE = torch.bfloat16
VOICES = ("caramel-2-female", "caramel-2-male")
STYLES = {
    "normal": "",
    "thinking": "thoughtful and warm, speaking clearly with little pauses",
    "happy": "warm, smiling, cheerful tone",
    "excited": "joyful, warm and animated, speaking clearly at an easy pace",
    "serious": "serious, lower pitched, slow and restrained",
    "shout": "shouting loudly, projecting the voice over a long distance",
}
SCHEDULES = {
    "cosine125_180": ("cosine", 1.25, 1.80),
    "cosine130_185": ("cosine", 1.30, 1.85),
    "linear120_185": ("linear", 1.20, 1.85),
    "flat125": ("flat", 1.25, 1.25),
}
SAMPLE_RATE = 48000

BOS_ID = 1
AUDIO_START_ID = 101
PAUSE_TOKENS = {"<p:200>": 73442, "<p:500>": 73443, "<p:900>": 73444}
PAUSE_RE = re.compile("(" + "|".join(map(re.escape, PAUSE_TOKENS)) + ")")

# PyTorch's Windows wheels have no flash attention; this avoids a warning on every run.
torch.backends.cuda.enable_flash_sdp(False)


# ---------------------------------------------------------------------------
# Tokenizer
# ---------------------------------------------------------------------------

class CaramelTokenizer:
    def __init__(self, path: Path):
        self._tok = Tokenizer.from_file(str(path))

    def encode(self, text: str) -> List[int]:
        text = re.sub(r"\s+", " ", text.strip())
        if not text:
            raise ValueError("Input text cannot be empty.")
        ids = [BOS_ID]
        for chunk in PAUSE_RE.split(text):
            if chunk in PAUSE_TOKENS:
                ids.append(PAUSE_TOKENS[chunk])
            elif chunk.strip():
                ids.extend(self._tok.encode(chunk.strip(), add_special_tokens=False).ids)
        return ids


# ---------------------------------------------------------------------------
# Caramel-2 Transformer Backbone
# ---------------------------------------------------------------------------

def _load(path: Path, dtype: torch.dtype, device: torch.device = DEVICE) -> Dict[str, torch.Tensor]:
    """Read tensors one at a time straight to the GPU, so system RAM use stays low."""
    with safe_open(str(path), framework="pt", device=str(device)) as f:
        return {k: f.get_tensor(k).to(dtype) for k in f.keys()}


def _rotate_half(x: torch.Tensor) -> torch.Tensor:
    a, b = x.chunk(2, dim=-1)
    return torch.cat([-b, a], dim=-1)


def _apply_rope(x: torch.Tensor, cos: torch.Tensor, sin: torch.Tensor) -> torch.Tensor:
    xf = x.float()
    return (xf * cos + _rotate_half(xf) * sin).to(x.dtype)


class RMSNorm(nn.Module):
    def __init__(self, dim: int, eps: float):
        super().__init__()
        self.weight = nn.Parameter(torch.ones(dim))
        self.eps = eps

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        xf = x.float()
        return (xf * torch.rsqrt(xf.square().mean(-1, keepdim=True) + self.eps) * self.weight.float()).to(x.dtype)


class RotaryTable:
    def __init__(self, head_dim: int, theta: float, max_pos: int, orig_max_pos: int,
                 short_factor: List[float], long_factor: List[float], cache_len: int):
        scale = max_pos / orig_max_pos
        factor = math.sqrt(1.0 + math.log(scale) / math.log(orig_max_pos))
        inv_freq = 1.0 / (theta ** (np.arange(0, head_dim, 2, dtype=np.float32) / head_dim))
        ext = np.array(long_factor if max_pos > orig_max_pos else short_factor, dtype=np.float32)
        freqs = np.outer(np.arange(cache_len, dtype=np.float32), 1.0 / ext) * inv_freq
        angles = np.concatenate([freqs, freqs], axis=-1)
        self.cos = torch.tensor(np.cos(angles) * factor, dtype=torch.float32, device=DEVICE)
        self.sin = torch.tensor(np.sin(angles) * factor, dtype=torch.float32, device=DEVICE)

    def slice(self, length: int, offset: int = 0) -> Tuple[torch.Tensor, torch.Tensor]:
        return self.cos[offset:offset + length], self.sin[offset:offset + length]


class KVCache:
    """Preallocated keys and values for every layer of one stack, written in place."""

    def __init__(self, past_k: torch.Tensor, past_v: torch.Tensor, batch: int, capacity: int):
        layers, _, heads, n, dim = past_k.shape
        self.k = torch.zeros((layers, batch, heads, capacity, dim), dtype=DTYPE, device=DEVICE)
        self.v = torch.zeros_like(self.k)
        self.k[:, :, :, :n] = past_k
        self.v[:, :, :, :n] = past_v


class Attention(nn.Module):
    def __init__(self, hidden: int, heads: int, kv_heads: int, head_dim: int):
        super().__init__()
        self.heads = heads
        self.kv_heads = kv_heads
        self.head_dim = head_dim
        self.q_dim = heads * head_dim
        self.kv_dim = kv_heads * head_dim
        self.qkv_proj = nn.Linear(hidden, self.q_dim + 2 * self.kv_dim, bias=False)
        self.o_proj = nn.Linear(self.q_dim, hidden, bias=False)

    def forward(self, x, rope, cache: Optional[Tuple[torch.Tensor, torch.Tensor]], pos: int, mask):
        B, L, _ = x.shape
        q, k, v = self.qkv_proj(x).split([self.q_dim, self.kv_dim, self.kv_dim], dim=-1)
        q = q.view(B, L, self.heads, self.head_dim).transpose(1, 2)
        k = k.view(B, L, self.kv_heads, self.head_dim).transpose(1, 2)
        v = v.view(B, L, self.kv_heads, self.head_dim).transpose(1, 2)
        if rope is not None:
            q, k = _apply_rope(q, *rope), _apply_rope(k, *rope)
        if cache is not None:
            kc, vc = cache
            kc[:, :, pos:pos + L] = k
            vc[:, :, pos:pos + L] = v
            k, v = kc[:, :, :pos + L], vc[:, :, :pos + L]
        if self.kv_heads != self.heads:
            rep = self.heads // self.kv_heads
            k, v = k.repeat_interleave(rep, dim=1), v.repeat_interleave(rep, dim=1)
        out = F.scaled_dot_product_attention(q, k, v, attn_mask=mask)
        return self.o_proj(out.transpose(1, 2).reshape(B, L, self.q_dim))


class SwiGLU(nn.Module):
    def __init__(self, hidden: int, intermediate: int):
        super().__init__()
        self.gate_up_proj = nn.Linear(hidden, 2 * intermediate, bias=False)
        self.down_proj = nn.Linear(intermediate, hidden, bias=False)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        g, u = self.gate_up_proj(x).chunk(2, dim=-1)
        return self.down_proj(F.silu(g) * u)


class TransformerBlock(nn.Module):
    def __init__(self, hidden: int, intermediate: int, heads: int, kv_heads: int, head_dim: int, eps: float):
        super().__init__()
        self.self_attn = Attention(hidden, heads, kv_heads, head_dim)
        self.mlp = SwiGLU(hidden, intermediate)
        self.input_layernorm = RMSNorm(hidden, eps)
        self.post_attention_layernorm = RMSNorm(hidden, eps)

    def forward(self, x, rope, cache, pos, mask):
        x = x + self.self_attn(self.input_layernorm(x), rope, cache, pos, mask)
        return x + self.mlp(self.post_attention_layernorm(x))


class TransformerStack(nn.Module):
    def __init__(self, hidden: int, intermediate: int, layers: int, heads: int, kv_heads: int,
                 head_dim: int, eps: float, vocab_size: int = 0, rope: Optional[RotaryTable] = None):
        super().__init__()
        if vocab_size > 0:
            self.embed_tokens = nn.Embedding(vocab_size, hidden)
        self.layers = nn.ModuleList(
            TransformerBlock(hidden, intermediate, heads, kv_heads, head_dim, eps) for _ in range(layers))
        self.norm = RMSNorm(hidden, eps)
        self._rope = rope

    def forward(self, x: torch.Tensor, cache: Optional[KVCache] = None, pos: int = 0) -> torch.Tensor:
        """With a cache, attend causally from position `pos`. Without one, attend in both directions."""
        L = x.shape[1]
        rope = self._rope.slice(L, pos) if self._rope is not None else None
        mask = None
        if cache is not None and L > 1:
            mask = torch.ones(L, pos + L, dtype=torch.bool, device=x.device).tril(pos)
        for i, layer in enumerate(self.layers):
            x = layer(x, rope, (cache.k[i], cache.v[i]) if cache is not None else None, pos, mask)
        return self.norm(x)


class BottleneckQuantizer(nn.Module):
    def __init__(self, dim: int, latent_dim: int, scale: int):
        super().__init__()
        self.scale = float(scale)
        self.in_proj = nn.Linear(dim, latent_dim, bias=True)
        self.out_proj = nn.Linear(latent_dim, dim, bias=True)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.out_proj(torch.round(torch.tanh(self.in_proj(x)) * self.scale) / self.scale)


class PatchEncoder(nn.Module):
    def __init__(self, cfg: dict, kv_heads: int, eps: float, rope: RotaryTable, feat_dim: int):
        super().__init__()
        h = cfg["hidden_size"]
        self.special_token = nn.Parameter(torch.zeros(1, 1, 1, h))
        self.in_proj = nn.Linear(feat_dim, h, bias=True)
        self.encoder = TransformerStack(h, cfg["intermediate_size"], cfg["num_layers"],
                                        cfg["num_heads"], kv_heads, cfg["head_dim"], eps, rope=rope)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        B, T, P, _ = x.shape
        h = self.in_proj(x)
        cls = self.special_token.expand(B, T, 1, h.shape[-1])
        out = self.encoder(torch.cat([cls, h], dim=2).reshape(B * T, P + 1, h.shape[-1]))
        return out[:, 0, :].reshape(B, T, -1)


class TimeMLP(nn.Module):
    def __init__(self, dim: int):
        super().__init__()
        self.linear_1 = nn.Linear(dim, dim, bias=True)
        self.linear_2 = nn.Linear(dim, dim, bias=True)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.linear_2(F.silu(self.linear_1(x)))


class FlowEstimator(nn.Module):
    def __init__(self, cfg: dict, kv_heads: int, eps: float, rope: RotaryTable, feat_dim: int):
        super().__init__()
        h = cfg["hidden_size"]
        self.hidden = h
        self.in_proj = nn.Linear(feat_dim, h, bias=True)
        self.cond_proj = nn.Linear(feat_dim, h, bias=True)
        self.out_proj = nn.Linear(h, feat_dim, bias=True)
        self.time_mlp = TimeMLP(h)
        self.delta_time_mlp = TimeMLP(h)
        self.decoder = TransformerStack(h, cfg["intermediate_size"], cfg["num_layers"],
                                        cfg["num_heads"], kv_heads, cfg["head_dim"], eps, rope=rope)

    def _sin_emb(self, val: float) -> torch.Tensor:
        half = self.hidden // 2
        freq = np.exp(np.arange(half, dtype=np.float32) * -(math.log(10000.0) / (half - 1)))
        ang = 1000.0 * float(val) * freq
        return torch.tensor(np.concatenate([np.sin(ang), np.cos(ang)])[None, :], dtype=DTYPE, device=DEVICE)

    def time_table(self, t_span: np.ndarray) -> torch.Tensor:
        dt0 = self.delta_time_mlp(self._sin_emb(0.0))
        return torch.stack([self.time_mlp(self._sin_emb(float(t))) + dt0 for t in t_span[:-1]])[:, :, None, :]

    def velocity(self, x, both_mu, t_emb, both_cond) -> torch.Tensor:
        xp = self.in_proj(x)
        seq = torch.cat([both_mu, t_emb.expand(both_mu.shape[0], 1, self.hidden), both_cond,
                         torch.cat([xp, xp])], dim=1)
        hidden = self.decoder(seq)
        return self.out_proj(hidden[:, both_cond.shape[1] + both_mu.shape[1] + 1:, :])


class CaramelAcousticModel(nn.Module):
    def __init__(self, cfg: dict):
        super().__init__()
        b = cfg["backbone"]
        lm_rope = RotaryTable(b["head_dim"], b["rope_theta"], b["max_pos"], b["rope_orig_max_pos"],
                              b["rope_short_factor"], b["rope_long_factor"], cfg["max_length"])
        local_rope = RotaryTable(cfg["flow"]["head_dim"], b["rope_theta"], b["max_pos"], b["rope_orig_max_pos"],
                                 b["rope_short_factor"], b["rope_long_factor"], 64)
        # Built without memory; load_checkpoint() puts the real weights in.
        with torch.device("meta"):
            self.base_lm = TransformerStack(b["hidden_size"], b["intermediate_size"], b["num_layers"],
                                            b["num_heads"], b["num_kv_heads"], b["head_dim"], b["rms_eps"],
                                            vocab_size=b["vocab_size"], rope=lm_rope)
            self.residual_lm = TransformerStack(b["hidden_size"], b["intermediate_size"], b["residual_layers"],
                                                b["num_heads"], b["num_kv_heads"], b["head_dim"], b["rms_eps"],
                                                rope=None if b["residual_no_rope"] else lm_rope)
            self.feat_encoder = PatchEncoder(cfg["encoder"], b["num_kv_heads"], b["rms_eps"], local_rope,
                                             cfg["feat_dim"])
            self.estimator = FlowEstimator(cfg["flow"], b["num_kv_heads"], b["rms_eps"], local_rope, cfg["feat_dim"])
            self.fsq_layer = BottleneckQuantizer(b["hidden_size"], cfg["fsq_dim"], cfg["fsq_scale"])
            self.enc_to_lm_proj = nn.Linear(cfg["encoder"]["hidden_size"], b["hidden_size"], bias=True)
            self.lm_to_dit_proj = nn.Linear(b["hidden_size"], cfg["flow"]["hidden_size"], bias=True)
            self.res_to_dit_proj = nn.Linear(b["hidden_size"], cfg["flow"]["hidden_size"], bias=True)
            self.fusion_concat_proj = nn.Linear(b["hidden_size"] * 2, b["hidden_size"], bias=True)
            self.stop_proj = nn.Linear(b["hidden_size"], b["hidden_size"], bias=True)
            self.stop_head = nn.Linear(b["hidden_size"], 2, bias=False)

    def load_checkpoint(self, path: Path) -> None:
        # Everything is prepared in system RAM, one piece at a time, and only the finished piece goes to the GPU.
        # Preparing on the GPU leaves about 500 MB of gaps, and on a 4 GB card that slows down everything else.
        raw = {}
        with safe_open(str(path), framework="pt", device="cpu") as f:
            names = set(f.keys())
            for k in sorted(names):
                pre, _, last = k.rpartition(".self_attn.") if ".self_attn." in k else k.rpartition(".mlp.")
                fuse = {"q_proj.weight": ("self_attn", "qkv", ("q", "k", "v")),
                        "gate_proj.weight": ("mlp", "gate_up", ("gate", "up"))}.get(last)
                name = k
                if fuse:  # fuse projection weights: fewer GPU calls per layer
                    part, joined, pieces = fuse
                    name = f"{pre}.{part}.{joined}_proj.weight"
                    x = torch.cat([f.get_tensor(f"{pre}.{part}.{n}_proj.weight") for n in pieces])
                elif last in ("k_proj.weight", "v_proj.weight", "up_proj.weight"):
                    continue  # joined above
                else:
                    x = f.get_tensor(k)
                name = name[len("feat_decoder."):] if name.startswith("feat_decoder.estimator.") else name
                # The word table is only needed once per line, so it doesn't have to take up GPU memory.
                raw[name] = x.to(DTYPE).clone() if name.startswith("base_lm.embed_tokens.") else x.to(DEVICE, DTYPE)
        self.load_state_dict(raw, strict=True, assign=True)
        self.requires_grad_(False).eval()


# ---------------------------------------------------------------------------
# Caramel-2 Audio Vocoder
# ---------------------------------------------------------------------------

def _snake(x: torch.Tensor, a: torch.Tensor) -> torch.Tensor:
    return x + (1.0 / (a + 1e-9)) * torch.sin(a * x).square()


class CaramelVocoder:
    """Works on (batch, channels, time). The weights are stored in MLX's channels-last layout."""

    def __init__(self, path: Path, rates: List[int]):
        sd = _load(path, torch.float32, torch.device("cpu"))

        def chan(name):  # bias, scale or snake parameter, one per channel
            return sd[name].reshape(1, -1, 1).to(DEVICE)

        def conv(name):  # (out, time, in) -> (out, in, time)
            return sd[name].transpose(1, 2).contiguous().to(DEVICE)

        self.in0 = (conv("in0.w"), chan("in0.b"), int(sd["in0.w"].shape[0]))
        self.in1 = (conv("in1.w"), chan("in1.b"))
        self.blocks = []
        for bi, stride in enumerate(rates):
            bp = f"b{bi}"
            rus = []
            for ri, dil in enumerate((1, 3, 9)):
                rp = f"{bp}.r{ri}"
                rus.append((chan(f"{rp}.a0"), conv(f"{rp}.w1"), chan(f"{rp}.b1"), int(sd[f"{rp}.w1"].shape[0]),
                            dil, 6 * dil, chan(f"{rp}.a2"), conv(f"{rp}.w3"), chan(f"{rp}.b3")))
            up_w = sd[f"{bp}.up_w"].permute(2, 0, 1).contiguous().to(DEVICE)  # (out, time, in) -> (in, out, time)
            self.blocks.append((chan(f"{bp}.sr_scale"), chan(f"{bp}.sr_bias"), chan(f"{bp}.up_a"), up_w,
                                chan(f"{bp}.up_b"), stride, math.ceil(stride / 2) * 2 - (stride % 2), rus))
        self.out = (chan("out.a"), conv("out.w"), chan("out.b"))

    @torch.inference_mode()
    def decode(self, latents: torch.Tensor, state: Optional[dict] = None, chunk: int = 32) -> np.ndarray:
        """Decode latents of shape (1, time, features), carrying convolution history in `state` between calls.

        Long input is split into chunks, which gives the same samples and keeps GPU memory small.
        """
        state = {} if state is None else state
        return np.concatenate([self._decode(part, state) for part in latents.split(chunk, dim=1)])

    def _decode(self, latents: torch.Tensor, state: dict) -> np.ndarray:
        def causal(key, x, w, b, pad, groups=1, dil=1):
            # Each chunk needs exactly the inputs covered by left padding.
            x = torch.cat([state[key], x], dim=2) if key in state else F.pad(x, (pad, 0))
            state[key] = x[:, :, -pad:].clone()
            return F.conv1d(x, w, dilation=dil, groups=groups) + b

        w, b, groups = self.in0
        x = causal("in", latents.float().transpose(1, 2), w, b, 6, groups)
        x = F.conv1d(x, self.in1[0]) + self.in1[1]
        for i, (sr_s, sr_b, up_a, up_w, up_b, stride, trim, rus) in enumerate(self.blocks):
            x = F.conv_transpose1d(_snake(x * sr_s + sr_b, up_a), up_w, stride=stride)
            if trim:
                # A transposed convolution overlaps the next chunk.
                # Accumulate that tail before bias or the nonlinear residual layers.
                tail = x[:, :, -trim:].clone()
                x = x[:, :, :-trim]
                if i in state:
                    x = torch.cat([x[:, :, :trim] + state[i], x[:, :, trim:]], dim=2)
                state[i] = tail
            x = x + up_b
            for j, (a0, w1, b1, g1, dil, pad, a2, w3, b3) in enumerate(rus):
                y = causal((i, j), _snake(x, a0), w1, b1, pad, g1, dil)
                x = x + F.conv1d(_snake(y, a2), w3) + b3
        a, w, b = self.out
        return torch.tanh(causal("out", _snake(x, a), w, b, 6))[0, 0].cpu().numpy()


# ---------------------------------------------------------------------------
# Output Voice Conditioning & Loudness Mastering
# ---------------------------------------------------------------------------

def _master_audio(audio: np.ndarray, rate: int = SAMPLE_RATE, target_lufs: float = -16.0) -> np.ndarray:
    x = np.asarray(audio, dtype=np.float64)
    if np.max(np.abs(x)) < 0.001:
        return x.astype(np.float32)

    # Clean voice high-pass at 72 Hz + subtle +1 dB presence at 2.7 kHz (Q = 0.8)
    sos = signal.butter(2, 72, btype="highpass", fs=rate, output="sos")
    y = signal.sosfilt(sos, x)
    w = 2.0 * math.pi * 2700.0 / rate
    a = 10.0 ** (1.0 / 40.0)
    alpha = math.sin(w) / 1.6
    mid = -2.0 * math.cos(w)
    y = signal.lfilter([1.0 + alpha * a, mid, 1.0 - alpha * a],
                       [1.0 + alpha / a, mid, 1.0 - alpha / a], y)

    # Output voice conditioning
    ffmpeg = shutil.which("ffmpeg") or ("/opt/homebrew/bin/ffmpeg" if Path("/opt/homebrew/bin/ffmpeg").exists() else None)
    if ffmpeg:
        scale = min(1.0, 0.80 / max(float(np.max(np.abs(y))), 1e-9))
        fmt = ["-f", "f32le", "-ar", str(rate), "-ac", "1"]
        ff = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error"]
        enc = subprocess.check_output(
            ff + fmt + ["-i", "-", "-c:a", "libopus", "-application", "voip", "-b:a", "48k",
                        "-frame_duration", "20", "-vbr", "on", "-f", "ogg", "-"],
            input=(y * scale).astype("<f4").tobytes(),
        )
        dec = subprocess.check_output(ff + ["-f", "ogg", "-c:a", "libopus", "-i", "-"] + fmt + ["-"], input=enc)
        y = np.frombuffer(dec, "<f4").astype(np.float64)[:len(y)] / scale

    # Single-gain -16 LUFS normalization with smooth transient true-peak limiter (preserves natural dynamics)
    padded = np.pad(y, (0, max(0, round(rate * 0.4) - len(y))))
    with np.errstate(divide="ignore", invalid="ignore"):
        before = float(pyln.Meter(rate).integrated_loudness(padded))
    gain = min(24.0, target_lufs - before) if (np.isfinite(before) and before > -55.0) else 0.0
    size = rate // 1000
    peaks = np.maximum.reduceat(np.abs(y), np.arange(0, len(y), size))
    ceiling = 10.0 ** (-1.35 / 20.0)
    for _ in range(3):
        factor = 10.0 ** (gain / 20.0)
        trim = np.minimum(0.0, 20.0 * np.log10(ceiling / np.maximum(peaks * factor, 1e-9)))
        if trim.min() < 0.0:
            held = ndimage.minimum_filter1d(trim, 45, origin=10, mode="nearest")
            smooth = ndimage.gaussian_filter1d(held, 4, truncate=2.5, mode="nearest")
            env = np.interp(np.arange(len(y)) / size, np.arange(len(smooth)), smooth)
            out = y * (10.0 ** ((gain + env) / 20.0))
        else:
            out = y * factor
        out_pad = np.pad(out, (0, max(0, round(rate * 0.4) - len(out))))
        with np.errstate(divide="ignore", invalid="ignore"):
            after = float(pyln.Meter(rate).integrated_loudness(out_pad))
        if not np.isfinite(after) or not np.isfinite(before) or before <= -55.0 or gain >= 24.0 or (target_lufs - after) < 0.06:
            break
        gain = min(24.0, gain + target_lufs - after)
    peak = float(np.max(np.abs(out)))
    if peak > ceiling:
        out = out * (ceiling / peak)
    return out.astype(np.float32)


# ---------------------------------------------------------------------------
# High-Level Caramel-2 Engine
# ---------------------------------------------------------------------------

def _guidance_schedule(n_steps: int, name: str = "cosine125_180") -> Tuple[np.ndarray, np.ndarray, int]:
    kind, lo, hi = SCHEDULES[name]
    t = np.linspace(1.0, 0.0, n_steps + 1, dtype=np.float32)
    t = t + (np.cos(math.pi / 2.0 * t) - 1.0 + t)
    zero = max(1, int((n_steps + 1) * 0.04))
    w = [0.0] * zero
    for i in range(n_steps - zero):
        u = i / max(1, n_steps - zero - 1)
        if kind == "cosine":
            u = (1.0 - math.cos(math.pi * u)) / 2.0
        elif kind == "flat":
            u = 0.0
        w.append(lo + (hi - lo) * u)
    return t, np.array(w, dtype=np.float32), zero


def _score_candidates(candidates: list, ref_feat: np.ndarray, sr: int = SAMPLE_RATE) -> int:
    """Rank batched candidates by single-voice clarity, clean pauses, speaker match, and pace consensus."""
    if len(candidates) == 1:
        return 0

    if ref_feat.ndim == 1:
        ref_vec = ref_feat.astype(np.float32)
    else:
        ref_flat = ref_feat.reshape(-1, ref_feat.shape[-1]).astype(np.float32)
        ref_norms = np.linalg.norm(ref_flat, axis=1)
        ref_vec = ref_flat[ref_norms >= np.percentile(ref_norms, 25)].mean(axis=0)
    ref_vec = ref_vec / (np.linalg.norm(ref_vec) + 1e-8)

    sos_voice = signal.butter(3, [80.0, 3400.0], btype="bandpass", fs=sr, output="sos")
    sos_mid = signal.butter(3, [150.0, 3400.0], btype="bandpass", fs=sr, output="sos")
    win, hop, nfft = int(0.030 * sr), int(0.010 * sr), 4096
    lag_lo, lag_hi, fry_lag = int(sr / 400), int(sr / 65), int(sr / 79)

    clean_durs = [len(w) / sr for _, w, stopped in candidates if stopped]
    all_durs = [len(w) / sr for _, w, _ in candidates]
    med_dur = float(np.median(clean_durs if clean_durs else all_durs))

    best_idx, best_score = 0, -1e9
    for idx, (patches_np, wav, stopped) in enumerate(candidates):
        dur = len(wav) / sr
        if len(wav) < win * 4:
            continue

        # 1. Single-voice harmonic clarity (HNR) & demonic/creaky vocal fry penalty
        band = signal.sosfilt(sos_voice, wav).astype(np.float32)
        n_f = (len(band) - win) // hop + 1
        strides = (band.strides[0] * hop, band.strides[0])
        frames = np.lib.stride_tricks.as_strided(band, shape=(n_f, win), strides=strides)
        frms = np.sqrt(np.mean(frames * frames, axis=1))
        p90 = float(np.percentile(frms, 90)) + 1e-8
        voiced = frames[frms > max(0.012, 0.25 * p90)]
        if len(voiced) >= 4:
            v = voiced - voiced.mean(axis=1, keepdims=True)
            spec = np.fft.rfft(v, n=nfft, axis=1)
            ac = np.fft.irfft(spec.real * spec.real + spec.imag * spec.imag, n=nfft, axis=1)
            e0 = ac[:, 0:1] + 1e-8
            r_win = ac[:, lag_lo:lag_hi] / e0
            peaks = r_win.max(axis=1)
            peak_lags = r_win.argmax(axis=1) + lag_lo
            hnr = float(np.median(peaks))
            fry_frac = float(np.mean(peak_lags > fry_lag))
        else:
            hnr, fry_frac = 0.0, 1.0

        # 2. Pause-gap crosstalk / background murmur penalty
        mid = signal.sosfilt(sos_mid, wav).astype(np.float32)
        m_frames = np.lib.stride_tricks.as_strided(mid, shape=(n_f, win), strides=(mid.strides[0] * hop, mid.strides[0]))
        mrms = np.sqrt(np.mean(m_frames * m_frames, axis=1))
        inner = mrms[15:-15] if len(mrms) > 40 else mrms
        mp90 = float(np.percentile(inner, 90)) + 1e-8
        quiet = inner[inner <= np.percentile(inner, 35)]
        bleed = float(np.percentile(quiet, 75)) / mp90 if len(quiet) else 0.0
        bleed_pen = max(0.0, bleed - 0.03)

        # 3. Speaker timbre fidelity in latent patch space
        flat = patches_np.reshape(-1, patches_np.shape[-1]).astype(np.float32)
        norms = np.linalg.norm(flat, axis=1)
        active = flat[norms >= np.percentile(norms, 25)] if len(flat) > 4 else flat
        cand_vec = active.mean(axis=0)
        sim = float(np.dot(cand_vec, ref_vec) / (np.linalg.norm(cand_vec) + 1e-8))

        # 4. Batch duration consensus & clean stop
        dur_dev = abs(dur - med_dur) / max(med_dur, 1.0)
        stop_pen = 0.0 if stopped else 3.5

        score = 2.6 * hnr - 2.2 * fry_frac - 3.5 * bleed_pen + 1.6 * sim - 2.2 * dur_dev - stop_pen
        if score > best_score:
            best_score, best_idx = score, idx

    return best_idx


class CaramelEngine:
    def __init__(self, weights_dir: Path = WEIGHTS):
        self.cfg = json.loads((weights_dir / "config.json").read_text(encoding="utf-8"))
        self.patch_size = int(self.cfg["patch_size"])
        self.feat_dim = int(self.cfg["feat_dim"])
        self.max_length = int(self.cfg["max_length"])

        self.tokenizer = CaramelTokenizer(weights_dir / "tokenizer.json")
        raw_voices = _load(weights_dir / "voices.safetensors", DTYPE)
        self.voices: Dict[str, Dict[str, object]] = {
            v: {
                **{n: raw_voices[f"{v}.{n}"] for n in ("bk", "bv", "rk", "rv")},
                "vec": raw_voices[f"{v}.vec"].float().cpu().numpy(),
            }
            for v in VOICES
            if f"{v}.bk" in raw_voices
        }
        self.model = CaramelAcousticModel(self.cfg)
        self.model.load_checkpoint(weights_dir / "model.safetensors")
        self.vocoder = CaramelVocoder(weights_dir / "vocoder.safetensors", self.cfg["vocoder_rates"])
        if DEVICE.type == "cuda":
            torch.cuda.empty_cache()

        self._sched_cache: Dict[Tuple[int, str], tuple] = {}
        self._patch_steps: Dict[Tuple[int, int, str], object] = {}

    def _get_schedule(self, n_steps: int, schedule: str = "cosine125_180"):
        key = (n_steps, schedule)
        if key not in self._sched_cache:
            t_span, w_np, zero = _guidance_schedule(n_steps, schedule)
            dts = [float(d) for d in t_span[:-1] - t_span[1:]]
            self._sched_cache[key] = (dts, w_np.tolist(), self.model.estimator.time_table(t_span), zero)
        return self._sched_cache[key]

    def _flow_step(self, x, both_mu, t_emb, both_cond, w: float, dt: float) -> torch.Tensor:
        pos_v, neg_v = self.model.estimator.velocity(x, both_mu, t_emb, both_cond).chunk(2)
        pf, nf = pos_v.float(), neg_v.float()
        st = (pf * nf).sum((1, 2), keepdim=True) / (nf.square().sum((1, 2), keepdim=True) + 1e-8)
        base = neg_v * st.to(pos_v.dtype)
        guided = base + (w * (pos_v - base).float()).to(pos_v.dtype)
        return x - dt * guided

    def _get_patch_step(self, batch: int, steps: int, schedule: str):
        """The fixed-shape part of one audio patch: draw the patch, decide whether to stop, and encode the patch.

        On CUDA it is recorded once as a graph and replayed, which avoids launching thousands of small operations.
        """
        key = (batch, steps, schedule)
        if key in self._patch_steps:
            return self._patch_steps[key]
        m = self.model
        dts, ws, t_embs, zero = self._get_schedule(steps, schedule)

        def step(lm_h, res_h, prev, noise):
            mu = torch.stack([m.lm_to_dit_proj(lm_h), m.res_to_dit_proj(res_h)], dim=1)
            both_mu = torch.cat([mu, torch.zeros_like(mu)])
            cond = m.estimator.cond_proj(prev)
            both_cond = torch.cat([cond, cond])
            pred = noise
            for j in range(zero, steps):
                pred = self._flow_step(pred, both_mu, t_embs[j], both_cond, ws[j], dts[j])
            stop = m.stop_head(F.silu(m.stop_proj(lm_h))).argmax(-1)
            return pred, stop, m.enc_to_lm_proj(m.feat_encoder(pred[:, None]))

        run = step
        if DEVICE.type == "cuda":
            hidden = self.cfg["backbone"]["hidden_size"]
            inputs = [torch.zeros(shape, dtype=DTYPE, device=DEVICE) for shape in (
                (batch, hidden), (batch, hidden),
                (batch, self.patch_size, self.feat_dim), (batch, self.patch_size, self.feat_dim))]
            step(*inputs)  # warm up before recording
            graph = torch.cuda.CUDAGraph()
            with torch.cuda.graph(graph):
                outputs = step(*inputs)

            def run(*args):
                for static, value in zip(inputs, args):
                    static.copy_(value)
                graph.replay()
                return tuple(out.clone() for out in outputs)

        self._patch_steps[key] = run
        return run

    def _prepare_prefix(self, text: str, voice: str, style: str, schedule: str, batch: int):
        if voice not in self.voices:
            raise ValueError(f"Unknown voice {voice!r}. Choose from: {', '.join(VOICES)}")
        if style not in STYLES:
            raise ValueError(f"Unknown tone {style!r}. Choose from: {', '.join(STYLES)}")
        if schedule not in SCHEDULES:
            raise ValueError(f"Unknown schedule {schedule!r}. Choose from: {', '.join(SCHEDULES)}")

        prompt_text = f"({STYLES[style]}){text}" if STYLES[style] else text
        text_ids = self.tokenizer.encode(prompt_text) + [AUDIO_START_ID]
        v = self.voices[voice]
        ref_len = int(v["bk"].shape[3])
        prefix_len = ref_len + len(text_ids)
        cap = min(4096, 6 * (len(text_ids) - 1) + 10)
        cap = min(cap, self.max_length - prefix_len - 1)
        if cap < 1:
            raise ValueError("The text is too long. Split it into shorter pieces.")

        m = self.model
        base_cache = KVCache(v["bk"], v["bv"], batch, prefix_len + cap)
        res_cache = KVCache(v["rk"], v["rv"], batch, prefix_len + cap)
        emb = m.base_lm.embed_tokens(torch.tensor([text_ids])).to(DEVICE).expand(batch, -1, -1)
        enc_out = m.base_lm(emb, base_cache, ref_len)
        res_out = m.residual_lm(m.fusion_concat_proj(torch.cat([enc_out, torch.zeros_like(enc_out)], dim=-1)),
                                res_cache, ref_len)
        return enc_out[:, -1], res_out[:, -1], base_cache, res_cache, prefix_len, cap

    @torch.inference_mode()
    def _patches(self, text: str, voice: str, seed: int, steps: int, style: str,
                 schedule: str, batch: int = 1) -> Iterator[Tuple[torch.Tensor, List[int]]]:
        """Yield one (batch, patch, features) step at a time, with a stop flag per take. Take k uses seed + k."""
        lm_h, res_h, base_cache, res_cache, prefix_len, cap = self._prepare_prefix(text, voice, style, schedule, batch)
        m = self.model
        patch_step = self._get_patch_step(batch, steps, schedule)
        noise = torch.stack([
            torch.randn((cap, self.patch_size, self.feat_dim), generator=torch.Generator().manual_seed(int(seed) + k))
            for k in range(batch)], dim=1).to(DEVICE, DTYPE)
        pred = torch.zeros_like(noise[0])

        for i in range(cap):
            pred, stop, emb = patch_step(lm_h, res_h, pred, noise[i])
            lm_q = m.fsq_layer(m.base_lm(emb, base_cache, prefix_len + i))
            res_h = m.residual_lm(m.fusion_concat_proj(torch.cat([lm_q, emb], dim=-1)), res_cache, prefix_len + i)[:, 0]
            lm_h = lm_q[:, 0]
            yield pred, (stop.tolist() if i > 2 else [0] * batch)

    def _patches_batch(self, text: str, voice: str, seed: int, steps: int, style: str,
                       schedule: str, batch_size: int) -> list:
        """Generate `batch_size` seeds in parallel."""
        b = max(1, min(4, int(batch_size)))
        seqs = [[] for _ in range(b)]
        done = [False] * b
        finish_lens = []
        runaway_cap = None
        for i, (pred, stops) in enumerate(self._patches(text, voice, seed, steps, style, schedule, b)):
            for k in range(b):
                if not done[k]:
                    seqs[k].append(pred[k:k + 1])
                    if stops[k]:
                        done[k] = True
                        finish_lens.append(i + 1)
            if all(done):
                break
            if b > 1 and len(finish_lens) >= (b + 1) // 2:
                runaway_cap = int(np.median(finish_lens) * 1.35) + 4
            if runaway_cap is not None and i + 1 >= runaway_cap:
                break
        return [(torch.cat(seqs[k], dim=1), done[k]) for k in range(b)]

    def stream(self, text: str, voice: str = VOICES[0], style: str = "normal",
               seed: int = 697, steps: int = 7) -> Iterator[np.ndarray]:
        """Yield contiguous mono samples as the model speaks, without writing a file."""
        state = {}
        pending = []
        for patch, stops in self._patches(text, voice, seed, steps, style, "cosine125_180"):
            pending.append(patch)
            if len(pending) == 2 or stops[0]:  # 320 ms of audio
                yield self.vocoder.decode(torch.cat(pending, dim=1), state)
                pending.clear()
            if stops[0]:
                return
        if pending:
            yield self.vocoder.decode(pending[0], state)

    def generate(self, text: str, voice: str = "caramel-2-female", seed: int = 697,
                 steps: int = 16, style: str = "normal", schedule: str = "cosine125_180",
                 output: Optional[Path] = None, best_of: int = 4) -> Tuple[Path, float, float]:
        if steps < 2:
            raise ValueError("steps must be at least 2.")
        t0 = time.perf_counter()
        decoded = [(patches.float().cpu().numpy(), self.vocoder.decode(patches), stopped)
                   for patches, stopped in self._patches_batch(text, voice, seed, steps, style, schedule, best_of)]
        best_idx = _score_candidates(decoded, self.voices[voice]["vec"], SAMPLE_RATE)
        wav = _master_audio(decoded[best_idx][1], SAMPLE_RATE)
        if DEVICE.type == "cuda":
            torch.cuda.empty_cache()

        OUT_DIR.mkdir(parents=True, exist_ok=True)
        if output is None:
            name = f"{voice}_{time.strftime('%Y%m%d_%H%M%S')}"
            out_path, take = OUT_DIR / f"{name}.wav", 2
            while out_path.exists():
                out_path, take = OUT_DIR / f"{name}_{take}.wav", take + 1
        else:
            output = Path(output)
            if output.suffix.lower() != ".wav":
                output = output.with_name(output.name + ".wav")
            out_path = output if output.is_absolute() else OUT_DIR / output.name
        out_path.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(out_path), wav, SAMPLE_RATE, subtype="PCM_24")

        elapsed = time.perf_counter() - t0
        duration = len(wav) / SAMPLE_RATE
        return out_path, duration, elapsed


def main():
    parser = argparse.ArgumentParser(description="Caramel-2 speech synthesis with PyTorch.")
    parser.add_argument("text", help="Text to speak (supports natural punctuation, um/uh, and <p:200>/<p:500>/<p:900>).")
    parser.add_argument("-v", "--voice", choices=VOICES, default="caramel-2-female", help="Voice (default: caramel-2-female).")
    parser.add_argument("--tone", choices=tuple(STYLES), default="normal", help="Delivery tone (default: normal).")
    parser.add_argument("--schedule", choices=tuple(SCHEDULES), default="cosine125_180", help="Guidance schedule.")
    parser.add_argument("-o", "--output", type=Path, help="Output file name, saved inside generations/ (or a full path).")
    parser.add_argument("--seed", type=int, default=697, help="Random seed (default: 697).")
    parser.add_argument("--steps", type=int, default=16, help="Flow steps (default: 16; 10 is faster).")
    parser.add_argument("--best-of", type=int, default=4, choices=(1, 2, 3, 4),
                        help="Parallel candidates to generate and auto-select from (default: 4).")
    args = parser.parse_args()

    if not args.text.strip():
        parser.error("there is no text to speak")
    if args.steps < 2:
        parser.error("--steps must be at least 2")
    if not (WEIGHTS / "model.safetensors").exists():
        parser.error(f"the model isn't in {WEIGHTS}. README.md has the download command.")

    engine = CaramelEngine()
    path, duration, elapsed = engine.generate(args.text, voice=args.voice, seed=args.seed, steps=args.steps,
                                              style=args.tone, schedule=args.schedule, output=args.output,
                                              best_of=args.best_of)
    print(f"Saved {path} ({duration:.2f}s audio in {elapsed:.2f}s)")


if __name__ == "__main__":
    main()
