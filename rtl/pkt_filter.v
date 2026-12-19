// pkt_filter: a small packet-filter peripheral used to produce real RTL
// traces for TraceLens.
//
// Register bus (single cycle request, response on bus_ready):
//   0x0000 CTRL        bit0 = enable
//   0x0004 FILTER_CFG  [1:0] = extra processing cycles, [31:0] = result mask
//   0x0008 STATUS      {frames_ok[15:0], frames_err[15:0]} (read only)
//   0x000C IRQ_MASK
//   0x0010 KEY0
//   0x0014 KEY1
//
// Packet path: a frame arrives on rx_valid/rx_data with rx_crc_ok. The FSM
// goes IDLE -> FILTER_ACTIVE, waits 2 + FILTER_CFG[1:0] cycles, then
//   - if the CRC was bad, sends an error response (data 0xDEAD0000, ERROR)
//   - sends the result frame (rx_data ^ FILTER_CFG, FILTER_DONE)
// and returns to IDLE.
`timescale 1ns/1ps
module pkt_filter (
    input  wire        clk,
    input  wire        rst_n,
    // register bus
    input  wire        bus_valid,
    input  wire        bus_write,
    input  wire [15:0] bus_addr,
    input  wire [31:0] bus_wdata,
    output reg         bus_ready,
    output reg  [31:0] bus_rdata,
    // packet in
    input  wire        rx_valid,
    input  wire [31:0] rx_data,
    input  wire        rx_crc_ok,
    output wire        rx_ready,
    // packet out
    output reg         tx_valid,
    output reg  [31:0] tx_data,
    output reg  [1:0]  tx_state,
    output reg         crc_err,     // pulses when a bad frame is detected
    output reg  [1:0]  state        // current filter state
);
    localparam S_IDLE = 2'd0, S_ACTIVE = 2'd1, S_DONE = 2'd2, S_ERROR = 2'd3;

    localparam A_CTRL = 16'h0000, A_CFG = 16'h0004, A_STATUS = 16'h0008,
               A_IRQ = 16'h000C, A_KEY0 = 16'h0010, A_KEY1 = 16'h0014;

    reg [31:0] ctrl, cfg, irq_mask, key0, key1;
    reg [15:0] frames_ok, frames_err;

    reg [31:0] frame;
    reg        frame_crc_ok;
    reg [2:0]  wait_cnt;
    reg        err_sent;

    assign rx_ready = (state == S_IDLE);

    // ---------------------------------------------------------------- bus
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            ctrl <= 0; cfg <= 0; irq_mask <= 0; key0 <= 0; key1 <= 0;
            bus_ready <= 0; bus_rdata <= 0;
        end else begin
            bus_ready <= bus_valid;
            if (bus_valid && bus_write) begin
                case (bus_addr)
                    A_CTRL: ctrl     <= bus_wdata;
                    A_CFG:  cfg      <= bus_wdata;
                    A_IRQ:  irq_mask <= bus_wdata;
                    A_KEY0: key0     <= bus_wdata;
                    A_KEY1: key1     <= bus_wdata;
                    default: ;
                endcase
            end
            if (bus_valid && !bus_write) begin
                case (bus_addr)
                    A_CTRL:   bus_rdata <= ctrl;
                    A_CFG:    bus_rdata <= cfg;
                    A_STATUS: bus_rdata <= {frames_ok, frames_err};
                    A_IRQ:    bus_rdata <= irq_mask;
                    A_KEY0:   bus_rdata <= key0;
                    A_KEY1:   bus_rdata <= key1;
                    default:  bus_rdata <= 32'hBAD0_0000;
                endcase
            end
        end
    end

    // ---------------------------------------------------------------- filter
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            state <= S_IDLE; tx_valid <= 0; tx_data <= 0; tx_state <= S_IDLE;
            crc_err <= 0; frame <= 0; frame_crc_ok <= 1; wait_cnt <= 0; err_sent <= 0;
            frames_ok <= 0; frames_err <= 0;
        end else begin
            tx_valid <= 0;
            crc_err  <= 0;
            case (state)
                S_IDLE: if (rx_valid) begin
                    frame        <= rx_data;
                    frame_crc_ok <= rx_crc_ok;
                    wait_cnt     <= 3'd2 + {1'b0, cfg[1:0]};
                    err_sent     <= 0;
                    state        <= S_ACTIVE;
                end
                S_ACTIVE: begin
                    if (wait_cnt != 0) begin
                        wait_cnt <= wait_cnt - 1;
                        if (wait_cnt == 1 && !frame_crc_ok) crc_err <= 1;
                    end else if (!frame_crc_ok && !err_sent) begin
                        tx_valid   <= 1;
                        tx_data    <= 32'hDEAD_0000;
                        tx_state   <= S_ERROR;
                        err_sent   <= 1;
                        frames_err <= frames_err + 1;
                    end else begin
                        tx_valid  <= 1;
                        tx_data   <= frame ^ cfg;
                        tx_state  <= S_DONE;
                        state     <= S_DONE;
                        if (frame_crc_ok) frames_ok <= frames_ok + 1;
                    end
                end
                S_DONE:  state <= S_IDLE;
                default: state <= S_IDLE;
            endcase
        end
    end
endmodule
