// $pmux with Yosys semantics: more than one select bit set => output undefined (x).
(* techmap_celltype = "$pmux" *)
module _pmux_x (A, B, S, Y);
  parameter WIDTH = 1;
  parameter S_WIDTH = 1;
  input  [WIDTH-1:0] A;
  input  [WIDTH*S_WIDTH-1:0] B;
  input  [S_WIDTH-1:0] S;
  output [WIDTH-1:0] Y;
  wire [WIDTH-1:0] sel [0:S_WIDTH];
  wire [S_WIDTH:0] seen;
  wire [S_WIDTH:0] multi;
  assign sel[0] = {WIDTH{1'b0}};
  assign seen[0] = 1'b0;
  assign multi[0] = 1'b0;
  genvar i;
  generate for (i = 0; i < S_WIDTH; i = i + 1) begin : g
    assign sel[i+1] = sel[i] | ({WIDTH{S[i]}} & B[i*WIDTH +: WIDTH]);
    assign seen[i+1] = seen[i] | S[i];
    assign multi[i+1] = multi[i] | (seen[i] & S[i]);
  end endgenerate
  assign Y = multi[S_WIDTH] ? {WIDTH{1'bx}} : (seen[S_WIDTH] ? sel[S_WIDTH] : A);
endmodule
