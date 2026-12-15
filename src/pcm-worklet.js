// AudioContext 负责把设备采样率转换为 16 kHz，音频线程只传递单声道样本。
class PcmCapture extends AudioWorkletProcessor {
  process(inputs) {
    const channel = inputs[0]?.[0];
    if (channel) this.port.postMessage(channel);
    return true;
  }
}

registerProcessor("pcm-capture", PcmCapture);
