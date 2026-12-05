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

  let module C_core = Circuit.With_interface (Pg_core_hc.I) (Pg_core_hc.O) in
  emit
    (Filename.concat out_dir "pg_core_hc.v")
    (C_core.create_exn ~name:"pg_core" Pg_core_hc.create)
