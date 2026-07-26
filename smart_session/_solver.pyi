import torch
import torch.nn as nn
from torch import Tensor



class CaptchaCRNN(nn.Module):
    def __init__(self) -> None: ...
    def forward(self, x: Tensor) -> Tensor: ...
device: torch.device
model: CaptchaCRNN
transform: object



def read_captcha(image_path: str) -> str: ...