(* Emit Verilog for HC-1 Hardcaml modules into build/ *)
open Hardcaml

let () =
  let module C = Circuit.With_interface (Pg_fifo_hc.I) (Pg_fifo_hc.O) in
  let circuit = C.create_exn ~name:"pg_fifo" Pg_fifo_hc.create in
  let out_path =
    if Array.length Sys.argv > 1 then Sys.argv.(1) else "pg_fifo_hc.v"
  in
  let oc = open_out out_path in
  Rtl.output
    ~output_mode:(Rtl.Output_mode.To_channel oc)
    Rtl.Language.Verilog
    circuit;
  close_out oc;
  Printf.printf "Emitted %s\n" out_path
