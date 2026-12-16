// 每个进程复用一个模型。标准输入、输出采用四字节小端长度加二进制正文。
// 录音和文本只在管道中传递，模型出错时由宿主重新拉起进程。
const sherpa = require('./sherpa-onnx-node')
const sampleRate = 16000

function readSamples(wav) {
  if (wav.length <= 44 || wav.length > 44 + 60 * sampleRate * 2 ||
      wav.length % 2 || wav.toString('ascii', 0, 4) !== 'RIFF' ||
      wav.toString('ascii', 8, 16) !== 'WAVEfmt ' || wav.readUInt32LE(16) !== 16 ||
      wav.readUInt16LE(20) !== 1 || wav.readUInt16LE(22) !== 1 ||
      wav.readUInt32LE(24) !== sampleRate || wav.readUInt16LE(34) !== 16 ||
      wav.toString('ascii', 36, 40) !== 'data' || wav.readUInt32LE(40) !== wav.length - 44) {
    throw new Error('Invalid PCM')
  }
  const samples = new Float32Array((wav.length - 44) / 2)
  for (let i = 0; i < samples.length; i++) {
    samples[i] = wav.readInt16LE(44 + i * 2) / 32768
  }
  return samples
}

function waveBuffer({ samples, sampleRate }) {
  if (!samples.length) throw new Error('Empty audio')
  const wav = Buffer.alloc(44 + samples.length * 2)
  wav.write('RIFF')
  wav.writeUInt32LE(wav.length - 8, 4)
  wav.write('WAVEfmt ', 8)
  wav.writeUInt32LE(16, 16)
  wav.writeUInt16LE(1, 20)
  wav.writeUInt16LE(1, 22)
  wav.writeUInt32LE(sampleRate, 24)
  wav.writeUInt32LE(sampleRate * 2, 28)
  wav.writeUInt16LE(2, 32)
  wav.writeUInt16LE(16, 34)
  wav.write('data', 36)
  wav.writeUInt32LE(wav.length - 44, 40)
  for (let i = 0; i < samples.length; i++) {
    wav.writeInt16LE(Math.round(Math.max(-1, Math.min(1, samples[i])) * 32767), 44 + 2 * i)
  }
  return wav
}

function detector() {
  const vad = new sherpa.Vad({
    sileroVad: {
      model: './silero_vad.onnx',
      threshold: 0.5,
      minSpeechDuration: 0.18,
      minSilenceDuration: 0.45,
      maxSpeechDuration: 24,
      windowSize: 512,
    },
    sampleRate,
    numThreads: 1,
  }, 62)
  return (samples) => {
    vad.reset()
    for (let offset = 0; offset < samples.length; offset += 512) {
      vad.acceptWaveform(samples.subarray(offset, offset + 512))
    }
    vad.flush()
    const segments = []
    while (!vad.isEmpty()) {
      const { start, samples } = vad.front()
      segments.push({ start, end: start + samples.length })
      vad.pop()
    }
    return segments
  }
}

function recognizer() {
  const detect = detector()
  const asr = new sherpa.OfflineRecognizer({
    featConfig: { sampleRate, featureDim: 80 },
    modelConfig: {
      whisper: {
        encoder: './base.en-encoder.int8.onnx',
        decoder: './base.en-decoder.int8.onnx',
        task: 'transcribe',
      },
      tokens: './base.en-tokens.txt',
      numThreads: 4,
      provider: 'cpu',
    },
  })

  return (wav) => {
    const samples = readSamples(wav)
    // VAD 在停顿处分段，单段最长 24 秒，低于 Whisper 的 30 秒上限。
    const segments = detect(samples)
    const words = []
    for (const [index, { start, end }] of segments.entries()) {
      const stream = asr.createStream()
      stream.acceptWaveform({ samples: samples.subarray(start, end), sampleRate })
      asr.decode(stream)
      const text = asr.getResult(stream).text.trim()
      if (!text) continue
      words.push(text)
      if (index + 1 < segments.length) writeFrame(Buffer.from(words.join(' ')), true)
    }
    return Buffer.from(words.join(' '))
  }
}

function synthesizer() {
  const tts = new sherpa.OfflineTts({
    model: {
      kokoro: {
        model: './model.int8.onnx',
        voices: './voices.bin',
        tokens: './tokens.txt',
        dataDir: './espeak-ng-data',
        lang: 'en-us',
      },
      numThreads: 4,
      provider: 'cpu',
    },
    maxNumSentences: 1,
  })
  return (input) => waveBuffer(tts.generate({ text: input.toString(), sid: 3, speed: 1 }))
}

function createEngine(mode) {
  if (mode === 'tts') return synthesizer()
  if (mode === 'asr') return recognizer()
  const detect = detector()
  return (wav) => Buffer.from([Number(detect(readSamples(wav)).length > 0)])
}

// 长度最高位标记中间结果。同步写出，避免下一段推理阻塞进度通知。
const { writeSync } = require('node:fs')
function writeFrame(result, partial = false) {
  const frame = Buffer.allocUnsafe(4 + result.length)
  frame.writeUInt32LE(result.length + (partial ? 0x80000000 : 0))
  result.copy(frame, 4)
  let offset = 0
  while (offset < frame.length) offset += writeSync(1, frame, offset, frame.length - offset)
}

const infer = createEngine(process.argv[2])
let pending = Buffer.alloc(0)
process.stdin.on('data', (part) => {
  pending = Buffer.concat([pending, part])
  if (pending.length < 4) return
  const length = pending.readUInt32LE()
  if (pending.length < length + 4) return
  // 宿主收到完整答复后才会写入下一个请求。
  const result = infer(pending.subarray(4))
  pending = Buffer.alloc(0)
  writeFrame(result)
})
