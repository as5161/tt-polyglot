# The film

Two minutes, no voice, made by a script. Nothing in it is drawn by hand:

| what you see | where it comes from |
|---|---|
| the unknown signal, the other cores, core 3's answer | one run of the chip's RTL ([`data.py`](data.py)), seed 110 of [`invent.py`](../test/learn/invent.py); the text under the waves is sigrok's |
| the program | what the learner wrote in that run |
| the remote controls | recordings from the [Flipper-IRDB](https://github.com/Lucaslhm/Flipper-IRDB) (CC0), and what the RTL said after hearing them ([`remotes.py`](../test/learn/remotes.py)) |
| the wall of 126 waves | a piece of the recording of every test |
| the four captures | the logic analyser on the Basys 3, 16 and 17 December 2026 ([`captures`](../fpga/basys3/captures)) |
| the netlist, the layers | the submission of the gds workflow ([`assets.py`](assets.py)) |
| the sound | a tick for each edge that is drawn ([`sound.py`](sound.py)) |

```sh
video/build.sh build/film tt_submission/       # about ten minutes; build/film/polyglot.mp4
```

[`film.js`](film.js) paints the frame of any moment, so `film.html` in that folder also plays in a browser.

## Speaking over it

The picture carries the story alone. For a voice, these are the moments:

| from | to say |
|---|---|
| 0:01 | Nobody has ever used this protocol. A random number generator has just made it up. |
| 0:09 | This is Polyglot, a protocol emulator for the Jane Street competition. It has four small processors. Three of them are busy with I²C and a UART. |
| 0:15 | The fourth listens to the unknown signal, and notes when each edge comes. |
| 0:23 | From the edges alone the host works out the code: a long pulse is a one, a short one a zero, after a header. |
| 0:30 | Then it writes a program for core 3, and says in the program what the timing has to be. |
| 0:42 | This line says that a one is high for 123 ticks. The assembler adds up every path. |
| 0:51 | The rest is proof. A SAT solver shows on the chip's Verilog that each instruction takes the time that was assumed. The netlist is proved equal to the Verilog, and the layout closes at 76 megahertz. |
| 1:05 | The program goes into core 3 while the other cores keep talking. It sends data that it has never heard, and the inventor's own receiver reads it. |
| 1:15 | We did this with two hundred random protocols. All two hundred worked. |
| 1:20 | Then we gave it real remote controls: a television, an air conditioner, a Lego robot. One press of one button. Eight thousand recordings, and it learned ninety-nine percent of them. |
| 1:30 | The library has 126 programs. |
| 1:35 | Eighteen of the protocols were drawn by lot, and programmed by AI agents that had only the manual. All eighteen worked on the first run. |
| 1:43 | And this is the chip on an FPGA board, read by a logic analyser. |
| 1:53 | This is the layout that goes to the fab. You can run the chip in your browser. |

`ffmpeg -i polyglot.mp4 -i voice.wav -filter_complex "[0:a]volume=0.35[m];[m][1:a]amix=duration=first:normalize=0[a]" -map 0:v -map "[a]" -c:v copy out.mp4`
puts a recording over it.
