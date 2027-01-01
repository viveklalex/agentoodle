// Runs beside the page: the microphone as whole numbers of 16 bits at 16,000 a second, 32 ms at a time.
class Mic extends AudioWorkletProcessor {
  constructor() { super(); this.step = sampleRate / 16000; this.at = 0; this.out = new Int16Array(512); this.n = 0; this.sum = 0; this.many = 0; }
  process(inputs) {
    const sound = inputs[0]?.[0];
    if (!sound) return true;
    for (let i = 0; i < sound.length; i++) {             // each new value is the mean of those it stands for
      this.sum += sound[i]; this.many++; this.at++;
      if (this.at >= this.step) {
        this.at -= this.step;
        this.out[this.n++] = Math.max(-1, Math.min(1, this.sum / this.many)) * 32767;
        this.sum = this.many = 0;
        if (this.n === this.out.length) { const full = this.out; this.port.postMessage(full.buffer, [full.buffer]); this.out = new Int16Array(512); this.n = 0; }
      }
    }
    return true;
  }
}
registerProcessor('agentoodle-mic', Mic);
