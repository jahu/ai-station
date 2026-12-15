/* global AudioWorkletProcessor, registerProcessor, sampleRate */
// The processor emits 20 ms of 16 kHz PCM at a time and never monitors the mic.
class AvatarMic extends AudioWorkletProcessor {
  constructor() {
    super();
    this.phase = this.sum = this.count = 0;
    this.block = new Int16Array(320);
    this.index = 0;
  }
  process(inputs) {
    const channel = inputs[0]?.[0];
    if (channel) {
      for (const sample of channel) {
        this.sum += sample;
        this.count++;
        this.phase += 16000;
        if (this.phase >= sampleRate) {
          this.phase -= sampleRate;
          this.block[this.index++] = Math.round(
            Math.max(-1, Math.min(1, this.sum / this.count)) * 32767,
          );
          this.sum = this.count = 0;
          if (this.index === 320) {
            this.port.postMessage(this.block, [this.block.buffer]);
            this.block = new Int16Array(320);
            this.index = 0;
          }
        }
      }
    }
    return true;
  }
}
registerProcessor("avatar-mic", AvatarMic);
