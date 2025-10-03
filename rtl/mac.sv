module mac (
  input clk, 
  input nrst,
  input [3:0][3:0] a,
  input [3:0][3:0] b,
  output logic [7:0] c
);

  logic [7:0] acc_c;

  always_comb begin
    acc_c = 0;
    for (int i=0; i<4; i=i+1) begin
      acc_c += a[i] + b[i];
    end
  end

  always@(posedge clk) begin
    if (!nrst) begin
      c <= 0;
    end else begin
      for (int i = 0; i<4; i=i+1) begin
        c <= acc_c;
      end
    end
  end

endmodule
