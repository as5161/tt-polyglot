// Lightweight deterministic stubs for tt_um_polyglot compositional equivalence.
`default_nettype none

module pg_host_spi (
    input  wire        clk,
    input  wire        rst_n,
    input  wire        cs_n,
    input  wire        sck,
    input  wire        mosi,
    output wire        miso,
    output wire        hw_en,
    output wire        hr_en,
    output wire        hr_peek,
    output wire [14:0] haddr,
    output wire [23:0] hwdata,
    output wire        sh_ld,
    output wire        sh_shift,
    output wire        sh_clr,
    input  wire        rd_msb,
    input  wire        rd_d23
);
  assign miso     = rd_msb ^ rd_d23 ^ cs_n;
  assign hw_en    = sck & ~cs_n;
  assign hr_en    = mosi & ~cs_n;
  assign hr_peek  = sck ^ mosi;
  assign haddr    = {5{cs_n, sck, mosi}};
  assign hwdata   = {8{cs_n, sck, mosi}};
  assign sh_ld    = sck & mosi;
  assign sh_shift = sck;
  assign sh_clr   = cs_n;
endmodule

module pg_cluster #(
    parameter AW = 8,
    parameter NC = 4
) (
    input  wire        clk,
    input  wire        rst_n,
    input  wire        hw_en,
    input  wire        hr_en,
    input  wire        hr_peek,
    input  wire [14:0] haddr,
    input  wire [23:0] hwdata,
    output wire [23:0] hrdata,
    input  wire        sh_ld,
    input  wire        sh_shift,
    input  wire        sh_clr,
    output wire        rd_msb,
    output wire        rd_d23,
    input  wire [31:0] pins_in,
    output wire [15:0] pout,
    output wire [15:0] poe
);
  assign hrdata = hwdata ^ {9'd0, haddr};
  assign rd_msb = sh_ld ^ sh_shift ^ sh_clr ^ (^pins_in[31:16]);
  assign rd_d23 = hw_en ^ hr_en ^ hr_peek;
  assign pout   = hwdata[15:0] ^ {1'b0, haddr} ^ {8'd0, pins_in[7:0]};
  assign poe    = hwdata[23:8] ^ pins_in[31:16];
endmodule
