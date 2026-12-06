(* Emit Verilog for HC-1 Hardcaml modules into the target build directory *)
open Hardcaml

let emit out_path circuit =
  let oc = open_out out_path in
  Rtl.output
    ~output_mode:(Rtl.Output_mode.To_channel oc)
    Rtl.Language.Verilog
    circuit;
  close_out oc;
  Printf.printf "Emitted %s\n" out_path

let () =
  let out_dir =
    if Array.length Sys.argv > 1 then Sys.argv.(1) else "."
  in
  let module C_fifo = Circuit.With_interface (Pg_fifo_hc.I) (Pg_fifo_hc.O) in
  emit
    (Filename.concat out_dir "pg_fifo_hc.v")
    (C_fifo.create_exn ~name:"pg_fifo" Pg_fifo_hc.create);

  let module C_pair = Circuit.With_interface (Pg_fifo_pair_hc.I) (Pg_fifo_pair_hc.O) in
  emit
    (Filename.concat out_dir "pg_fifo_pair_hc.v")
    (C_pair.create_exn ~name:"pg_fifo_pair" Pg_fifo_pair_hc.create);

  let module C_core6 = Circuit.With_interface (Pg_core_hc.Aw6.I) (Pg_core_hc.Aw6.O) in
  emit
    (Filename.concat out_dir "pg_core_hc.v")
    (C_core6.create_exn ~name:"pg_core" Pg_core_hc.Aw6.create);

  let module C_core8 = Circuit.With_interface (Pg_core_hc.Aw8_extir.I) (Pg_core_hc.Aw8_extir.O) in
  emit
    (Filename.concat out_dir "pg_core_aw8_extir_hc.v")
    (C_core8.create_exn ~name:"pg_core" Pg_core_hc.Aw8_extir.create);

  let module C_spi = Circuit.With_interface (Pg_host_spi_hc.I) (Pg_host_spi_hc.O) in
  emit
    (Filename.concat out_dir "pg_host_spi_hc.v")
    (C_spi.create_exn ~name:"pg_host_spi" Pg_host_spi_hc.create)
