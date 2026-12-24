// Plays recorded inputs into tt_um_polyglot at full speed and digests every
// output pin on every clock.
//
// A recording (make.py) is two streams of 32-bit words: A, the SPI frames of the
// host with the clocks between them, and B, the levels of the other 13 inputs
// with the number of clocks they last.  They come over a UART while the chip runs.
// Whenever the next word is not there yet the chip's clock stands still, so the
// chip sees an unbroken 60 MHz recording however slow the PC is.
//
//   from the PC   S          new recording       A|B n16 words   (little endian)
//                 G          that was all        ?   -> "PGR1"
//   to the PC     a|b        1,024 words of that stream have been used
//                 D digest32 clocks40
//
// SPDX-License-Identifier: Apache-2.0
`default_nettype none

module replay_core #(
    parameter DIV = 30,                 // clocks per UART bit: 2 Mbaud at 60 MHz
    parameter AW  = 13                  // each stream buffers 2^AW words
) (
    input  wire        clk,
    input  wire        rx,
    output reg         tx,
    output wire [15:0] led
);
  // ------------------------------------------------------------ UART in --
  reg [2:0] rxs = 3'b111;
  always @(posedge clk) rxs <= {rxs[1:0], rx};
  reg [7:0] rcnt = 0, rsh = 0;
  reg [3:0] rbit = 0;
  reg       rbusy = 0, rvalid = 0;
  always @(posedge clk) begin
    rvalid <= 1'b0;
    if (!rbusy) begin
      if (!rxs[2]) begin rbusy <= 1'b1; rcnt <= DIV + DIV / 2 - 2; rbit <= 0; end
    end else if (rcnt != 0) rcnt <= rcnt - 1'b1;
    else begin
      rcnt <= DIV - 1;
      rbit <= rbit + 1'b1;
      if (rbit == 4'd8) begin rbusy <= 1'b0; rvalid <= rxs[2]; end
      else rsh <= {rxs[2], rsh[7:1]};
    end
  end

  // --------------------------------------------------- commands and words --
  reg        start = 0, all = 0, hello = 0;
  reg [2:0]  cst = 0;                   // 0 command, 1..2 count, 3..6 the bytes of a word
  reg        csel = 0;
  reg [15:0] cleft = 0;
  reg [23:0] cw = 0;
  reg        wa = 0, wb = 0;
  reg [31:0] wd = 0;
  always @(posedge clk) begin
    start <= 1'b0; hello <= 1'b0; wa <= 1'b0; wb <= 1'b0;
    if (start) all <= 1'b0;
    if (rvalid)
      case (cst)
        3'd0:
          case (rsh)
            "S": start <= 1'b1;
            "G": all <= 1'b1;
            "?": hello <= 1'b1;
            "A": begin csel <= 1'b0; cst <= 3'd1; end
            "B": begin csel <= 1'b1; cst <= 3'd1; end
            default: ;
          endcase
        3'd1: begin cleft[7:0] <= rsh; cst <= 3'd2; end
        3'd2: begin cleft[15:8] <= rsh; cst <= 3'd3; end
        3'd3: begin cw[7:0] <= rsh; cst <= 3'd4; end
        3'd4: begin cw[15:8] <= rsh; cst <= 3'd5; end
        3'd5: begin cw[23:16] <= rsh; cst <= 3'd6; end
        default: begin
          wd <= {rsh, cw}; wa <= !csel; wb <= csel;
          cleft <= cleft - 1'b1;
          cst <= (cleft == 16'd1) ? 3'd0 : 3'd3;
        end
      endcase
  end

  wire [31:0] qa, qb;
  wire        ea, eb;                   // empty
  wire        ra, rb;                   // take the word that is showing
  replay_fifo #(.AW(AW)) u_a (.clk(clk), .clr(start), .w(wa), .d(wd), .r(ra), .q(qa), .empty(ea));
  replay_fifo #(.AW(AW)) u_b (.clk(clk), .clr(start), .w(wb), .d(wd), .r(rb), .q(qb), .empty(eb));

  // ----------------------------------------------------------- the clock --
  reg         primed = 0, done = 1;
  reg  [39:0] n = 0;                    // chip clocks so far
  wire        adv;
  wire        chip_clk;
  BUFGCE u_gate (.I(clk), .CE(adv), .O(chip_clk));

  // ------------------------------------------------------- B: the levels --
  reg  [12:0] level = 13'h0FF;
  reg  [18:0] left = 0;
  wire        b_next = (left == 0);
  wire        b_over = b_next && eb && all;               // this clock is the last one
  assign rb = !eb && ((adv && b_next) || (!primed && !done));
  always @(posedge clk)
    if (rb) begin level <= qb[12:0]; left <= qb[31:13]; end
    else if (adv && !b_next) left <= left - 1'b1;

  // --------------------------------------------- A: an operation in advance --
  // Read in the background, so that the player can take a whole operation at once.
  localparam L_OP = 2'd0, L_W0 = 2'd1, L_W1 = 2'd2, L_MORE = 2'd3;
  reg  [1:0]  lst = L_OP;
  reg         op_v = 0, op_frame = 0;
  reg  [30:0] op_idle = 0;
  reg  [17:0] op_count = 0;
  reg  [11:0] op_len = 0;
  reg  [31:0] op_w0 = 0, op_w1 = 0, more = 0;
  reg         more_v = 0;
  reg  [9:0]  words = 0;                                  // of the frame, still in the FIFO
  wire        take, take_more;
  wire        l_ok = (lst == L_OP) ? !op_v : (lst == L_MORE) ? (!more_v && !op_v) : 1'b1;
  assign ra = !ea && l_ok;
  wire        a_over = ea && all && !op_v && lst == L_OP;
  always @(posedge clk)
    if (start) begin lst <= L_OP; op_v <= 1'b0; more_v <= 1'b0; end
    else begin
      if (take) op_v <= 1'b0;
      if (take_more) more_v <= 1'b0;
      if (ra)
        case (lst)
          L_OP: begin
            op_frame <= qa[31]; op_idle <= qa[30:0]; op_count <= qa[29:12]; op_len <= qa[11:0];
            words <= (qa[11:0] + 12'd3) >> 2;
            if (qa[31]) lst <= L_W0; else op_v <= 1'b1;
          end
          L_W0: begin
            op_w0 <= qa; words <= words - 1'b1;
            if (words == 10'd1) begin op_v <= 1'b1; lst <= L_OP; end else lst <= L_W1;
          end
          L_W1: begin
            op_w1 <= qa; words <= words - 1'b1; op_v <= 1'b1;
            lst <= (words == 10'd1) ? L_OP : L_MORE;
          end
          default: begin
            more <= qa; more_v <= 1'b1; words <= words - 1'b1;
            if (words == 10'd1) lst <= L_OP;
          end
        endcase
    end

  // ------------------------------------------------------- A: the SPI pins --
  reg         cs = 1, sck = 1, mosi = 1;
  reg         busy = 0;
  reg  [30:0] idle = 0;
  reg  [17:0] reps = 0;
  reg  [15:0] at = 0;                                     // clock within the frame
  reg  [14:0] bits = 0;
  reg  [31:0] w0 = 0, w1 = 0, sh = 0;
  wire        on = (n >= 40'd11);                         // the recording's first 12 clocks are the reset
  wire        want_op = on && !busy && (idle <= 31'd1);
  wire [12:0] bitn = at[15:3];
  wire        edge_ = busy && (at[2:0] == 3'd0) && ({2'b0, bitn} < bits);       // a new bit on MOSI
  wire        word_ = edge_ && (bitn[4:0] == 5'd0) && (bitn != 0);
  wire        want_more = on && word_ && (bitn != 13'd32);
  wire [31:0] src = (bitn == 0) ? w0 : !word_ ? sh : (bitn == 13'd32) ? w1 : more;
  wire [15:0] end_ = {bits[12:0], 3'b000};                // 8 clocks a bit
  wire [15:0] at4 = at - 16'd4;
  assign take = adv && want_op && op_v;
  assign take_more = adv && want_more;

  assign adv = primed && !done && !(b_next && eb && !all) && !(want_op && !op_v && !a_over) && !(want_more && !more_v);

  always @(posedge clk)
    if (start) begin
      cs <= 1'b1; sck <= 1'b1; mosi <= 1'b1; busy <= 1'b0; idle <= 0;
    end else if (adv && on) begin
      if (n == 40'd11) begin sck <= 1'b0; mosi <= 1'b0; end
      if (busy) begin
        at <= at + 1'b1;
        if (at == 0) cs <= 1'b0;
        if (edge_) begin mosi <= src[31]; sh <= {src[30:0], 1'b0}; end
        sck <= (at >= 16'd4) && (at4 < end_) && !at4[2];
        if (at == end_ + 16'd4) cs <= 1'b1;
        if (at == end_ + 16'd8) begin
          at <= 0; reps <= reps - 1'b1;
          if (reps == 18'd1) busy <= 1'b0;
        end
      end else begin
        if (idle > 31'd1) idle <= idle - 1'b1;
        else if (!op_v) idle <= 0;
        else if (!op_frame) idle <= op_idle;
        else begin                                        // the first clock of a frame
          idle <= 0; busy <= 1'b1; at <= 16'd1; reps <= op_count; bits <= {op_len, 3'b000};
          w0 <= op_w0; w1 <= op_w1;
          cs <= 1'b0; sck <= 1'b0; mosi <= op_w0[31]; sh <= {op_w0[30:0], 1'b0};
        end
      end
    end

  // -------------------------------------------------------------- the chip --
  reg         rst_n = 0;
  wire [7:0]  uo_out, uio_out, uio_oe;
  tt_um_polyglot u_dut (
      .ui_in({cs, sck, mosi, level[12:8]}), .uo_out(uo_out), .uio_in(level[7:0]), .uio_out(uio_out), .uio_oe(uio_oe),
      .ena(1'b1), .clk(chip_clk), .rst_n(rst_n));

  reg  [31:0] digest = 0;
  reg         finished = 0;
  always @(posedge clk) begin
    finished <= 1'b0;
    if (start) begin
      primed <= 1'b0; done <= 1'b0; n <= 0; digest <= 32'hFFFFFFFF; rst_n <= 1'b0;
    end else begin
      if (rb && !primed) primed <= 1'b1;
      if (adv) begin
        n <= n + 1'b1;
        rst_n <= (n >= 40'd5);
        if (n >= 40'd16) digest <= {digest[30:0], digest[31] ^ digest[21] ^ digest[1] ^ digest[0]} ^ {8'h00, uo_out, uio_out, uio_oe};
        if (b_over) begin done <= 1'b1; finished <= 1'b1; end
      end
    end
  end

  // ----------------------------------------------------------- UART out --
  reg  [10:0] ua = 0, ub = 0;                              // words used since the last credit
  reg  [7:0]  owe_a = 0, owe_b = 0;
  reg         owe_d = 0, owe_h = 0;
  reg  [79:0] osh = 0;
  reg  [3:0]  oleft = 0, obit = 0;
  reg  [7:0]  ocnt = 0;
  reg  [9:0]  osr = 10'h3FF;
  initial tx = 1'b1;
  wire        idle_tx = (oleft == 0) && (obit == 0);
  wire        send_d = idle_tx && owe_d, send_h = idle_tx && !owe_d && owe_h;
  wire        send_a = idle_tx && !owe_d && !owe_h && (owe_a != 0), send_b = idle_tx && !owe_d && !owe_h && (owe_a == 0) && (owe_b != 0);
  wire        full_a = ra && (ua == 11'd1023), full_b = rb && (ub == 11'd1023);
  always @(posedge clk) begin
    if (start) begin ua <= 0; ub <= 0; owe_a <= 0; owe_b <= 0; owe_d <= 1'b0; end
    else begin
      if (ra) ua <= full_a ? 11'd0 : ua + 1'b1;
      if (rb) ub <= full_b ? 11'd0 : ub + 1'b1;
      owe_a <= owe_a + {7'd0, full_a} - {7'd0, send_a};
      owe_b <= owe_b + {7'd0, full_b} - {7'd0, send_b};
      if (finished) owe_d <= 1'b1; else if (send_d) owe_d <= 1'b0;
    end
    if (hello) owe_h <= 1'b1; else if (send_h) owe_h <= 1'b0;
    if (send_d) begin osh <= {n, digest, "D"}; oleft <= 4'd10; end
    else if (send_h) begin osh <= {48'd0, "1RGP"}; oleft <= 4'd4; end
    else if (send_a) begin osh <= "a"; oleft <= 4'd1; end
    else if (send_b) begin osh <= "b"; oleft <= 4'd1; end
    else if (obit == 0) begin
      if (oleft != 0) begin osr <= {1'b1, osh[7:0], 1'b0}; osh <= osh >> 8; oleft <= oleft - 1'b1; obit <= 4'd10; ocnt <= DIV - 1; end
    end else if (ocnt != 0) ocnt <= ocnt - 1'b1;
    else begin ocnt <= DIV - 1; osr <= {1'b1, osr[9:1]}; obit <= obit - 1'b1; end
    tx <= (obit == 0) ? 1'b1 : osr[0];
  end

  assign led = {adv, done, primed, 1'b0, n[27:16]};
endmodule

// First word shows by itself; a word becomes visible two clocks after it was written.
module replay_fifo #(parameter AW = 13) (
    input  wire        clk, clr, w, r,
    input  wire [31:0] d,
    output reg  [31:0] q,
    output wire        empty
);
  (* ram_style = "block" *) reg [31:0] mem[0:(1<<AW)-1];
  reg  [AW:0] wp = 0, wp1 = 0, wp2 = 0, rp = 0;
  wire [AW:0] rn = rp + {{AW{1'b0}}, r};
  assign empty = (rp == wp2);
  always @(posedge clk) begin
    if (w) mem[wp[AW-1:0]] <= d;
    q <= mem[rn[AW-1:0]];
    if (clr) begin wp <= 0; wp1 <= 0; wp2 <= 0; rp <= 0; end
    else begin wp <= wp + {{AW{1'b0}}, w}; wp1 <= wp; wp2 <= wp1; rp <= rn; end
  end
endmodule
`default_nettype wire
