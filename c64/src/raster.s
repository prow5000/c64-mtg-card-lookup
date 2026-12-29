; ============================================================================
; raster.s — VIC-II Bank 1 setup, NTSC-safe Split-Screen Raster IRQ,
;            custom charset copy, and subtle 6581 SID micro-SFX for mtg64.
; ============================================================================

        .export _video_init_bank1
        .export _video_set_mode
        .export _video_set_art_bg
        .export _video_set_txt_bg
        .export _video_restore_kernal
        .export _sid_init
        .export _sid_beep_click
        .export _sid_beep_chime
        .export _sid_beep_error
        .export _sid_silence

; Hardware registers
CIA1_ICR   = $DC0D
CIA2_PRA   = $DD00
CIA2_DDRA  = $DD02
VIC_CTRL1  = $D011
VIC_RASTER = $D012
VIC_CTRL2  = $D016
VIC_MEMPTR = $D018
VIC_IRQFLG = $D019
VIC_IRQMSK = $D01A
VIC_BORDER = $D020
VIC_BG0    = $D021

SID_BASE   = $D400
IRQ_VEC_LO = $0314
IRQ_VEC_HI = $0315
KERNAL_IRQ = $EA31
KERNAL_RTI = $EA81

; VIC Bank 3 ($C000-$FFFF) memory pointer constants (no Character ROM ghosts!):
;   $08 -> Bitmap at $E000 (offset $2000), Screen RAM at $C000 (offset $0000)
;   $12 -> Text Screen RAM at $C400 (offset $0400), Charset at $C800 (offset $0800)
MEMPTR_BITMAP = $08
MEMPTR_TEXT   = $12

; Raster split scanlines (NTSC 6567 R8 & PAL safe):
;   With YSCROLL=3 ($D011=$1B/$3B), active rows start at line $33 (51).
;   Rows 0..11 = lines $33..$92 (51..146). Row 12 starts at line $93 (147).
;   Triggering at $92 and switching in the right-border/hblank cleanly transitions
;   between row 11 and row 12 with zero jumping bottom scanline!
RASTER_TOP   = $28       ; Top border (safely above line 51)
RASTER_SPLIT = $92       ; Last scanline of row 11 (switch in hblank before $93)

; Zero-page temp pointers for charset copy (unused by cc65 runtime)
ZP_SRC = $FB
ZP_DST = $FD

.segment "RODATA"
charset_src:
        .incbin "../assets/charset.bin"

.segment "DATA"
art_bg_col:  .byte $00
txt_bg_col:  .byte $00
cur_mode:    .byte $00   ; 0=TEXT, 1=SPLIT, 2=FULL_ART
irq_active:  .byte $00
saved_irq_l: .byte $31
saved_irq_h: .byte $EA

.segment "CODE"

; ----------------------------------------------------------------------------
; void __fastcall__ video_init_bank1(void)
; Copies our 2048-byte custom MTG charset to $6800 and switches VIC-II to Bank 1.
; ----------------------------------------------------------------------------
_video_init_bank1:
        ; Copy 8 pages (2048 bytes) from charset_src -> $C800 (VIC Bank 3)
        lda #<charset_src
        sta ZP_SRC
        lda #>charset_src
        sta ZP_SRC+1
        lda #$00
        sta ZP_DST
        lda #$C8
        sta ZP_DST+1

        ldx #$08
        ldy #$00
@copy_loop:
        lda (ZP_SRC),y
        sta (ZP_DST),y
        iny
        bne @copy_loop
        inc ZP_SRC+1
        inc ZP_DST+1
        dex
        bne @copy_loop

        ; Ensure CIA2 Port A bits 0-1 are outputs (preserve IEC lines in bits 2-7!)
        lda CIA2_DDRA
        ora #$03
        sta CIA2_DDRA

        ; Select VIC-II Bank 3 ($C000-$FFFF): bits 0-1 = %00
        lda CIA2_PRA
        and #$FC
        sta CIA2_PRA

        ; Save current KERNAL IRQ vector
        lda IRQ_VEC_LO
        sta saved_irq_l
        lda IRQ_VEC_HI
        sta saved_irq_h

        ; Start in clean Text-Only mode (Bank 1, $6400 screen, $6800 charset)
        lda #$00
        jmp _video_set_mode

; ----------------------------------------------------------------------------
; void __fastcall__ video_set_art_bg(uint8_t color)
; ----------------------------------------------------------------------------
_video_set_art_bg:
        and #$0F
        sta art_bg_col
        lda cur_mode
        cmp #$02                 ; If currently in Full Art mode, apply immediately
        bne @done
        lda art_bg_col
        sta VIC_BG0
@done:
        rts

; ----------------------------------------------------------------------------
; void __fastcall__ video_set_txt_bg(uint8_t color)
; ----------------------------------------------------------------------------
_video_set_txt_bg:
        and #$0F
        sta txt_bg_col
        lda cur_mode
        bne @done
        lda txt_bg_col
        sta VIC_BG0
@done:
        rts

; ----------------------------------------------------------------------------
; Internal: disable raster IRQ and restore standard KERNAL IRQ cleanly.
; CRITICAL: Always called before Meatloaf IEC transfers so stock IEC & JiffyDOS
;           have zero raster IRQ interference!
; ----------------------------------------------------------------------------
stop_raster_irq:
        sei
        lda #$00
        sta VIC_IRQMSK           ; Disable VIC raster IRQ
        lda #$01
        sta VIC_IRQFLG           ; Acknowledge any pending raster IRQ
        lda #$81
        sta CIA1_ICR             ; Re-enable standard 60Hz CIA1 timer IRQ
        lda saved_irq_l
        sta IRQ_VEC_LO
        lda saved_irq_h
        sta IRQ_VEC_HI
        lda #$00
        sta irq_active
        cli
        rts

; ----------------------------------------------------------------------------
; void __fastcall__ video_set_mode(uint8_t mode)
;   A = 0: DISP_TEXT_ONLY  (40x25 custom charset at $6400, no raster IRQ)
;   A = 1: DISP_SPLIT      (rows 0-11 multicolor bitmap, rows 12-24 text)
;   A = 2: DISP_FULL_ART   (40x25 multicolor bitmap at $4000, no raster IRQ)
; ----------------------------------------------------------------------------
_video_set_mode:
        sta cur_mode
        cmp #$01
        beq @enter_split

        ; Text-Only or Full-Art: ensure raster IRQ is completely OFF
        jsr stop_raster_irq

        ; Make sure VIC Bank 3 is still active (in case IEC touched anything)
        lda CIA2_PRA
        and #$FC
        sta CIA2_PRA

        lda cur_mode
        cmp #$02
        beq @enter_full_art

        ; --- Mode 0: Crisp 40x25 Custom Charset Text ---
        lda #$1B                 ; Text mode, 25 rows, screen on
        sta VIC_CTRL1
        lda #$C8                 ; Hi-Res text, 40 cols
        sta VIC_CTRL2
        lda #MEMPTR_TEXT
        sta VIC_MEMPTR
        lda txt_bg_col
        sta VIC_BG0
        rts

@enter_full_art:
        ; --- Mode 2: Full-Screen 160x200 Koala Multicolor Bitmap ---
        lda #$3B                 ; Bitmap mode, 25 rows, screen on
        sta VIC_CTRL1
        lda #$D8                 ; Multicolor on, 40 cols
        sta VIC_CTRL2
        lda #MEMPTR_BITMAP
        sta VIC_MEMPTR
        lda art_bg_col
        sta VIC_BG0
        rts

@enter_split:
        ; --- Mode 1: Split-Screen Raster IRQ (Top 12 Bitmap / Bottom 13 Text) ---
        sei
        lda #$7F
        sta CIA1_ICR             ; Pause CIA1 timer IRQ (irq_split drives KERNAL_IRQ at 60Hz)
        lda CIA1_ICR             ; Clear any pending CIA1 IRQ flag
        ; Keep Bank 3 locked
        lda CIA2_PRA
        and #$FC
        sta CIA2_PRA

        ; Configure initial top-of-frame bitmap state
        lda #$3B
        sta VIC_CTRL1
        lda #$D8
        sta VIC_CTRL2
        lda #MEMPTR_BITMAP
        sta VIC_MEMPTR
        lda art_bg_col
        sta VIC_BG0

        ; Install top raster IRQ at line $28
        lda #<irq_top
        sta IRQ_VEC_LO
        lda #>irq_top
        sta IRQ_VEC_HI

        lda #RASTER_TOP
        sta VIC_RASTER
        lda VIC_CTRL1
        and #$7F                 ; Clear raster MSB (bit 8 = 0)
        sta VIC_CTRL1

        lda #$01
        sta VIC_IRQFLG           ; Clear pending raster flag
        sta VIC_IRQMSK           ; Enable VIC raster IRQ
        sta irq_active
        cli
        rts

; ----------------------------------------------------------------------------
; Top-of-frame IRQ (line $28): set Multicolor Bitmap for rows 0..11
; Does NOT call KERNAL_IRQ (called once per frame in irq_split instead).
; ----------------------------------------------------------------------------
irq_top:
        lda VIC_IRQFLG
        and #$01
        beq @not_raster_top

        sta VIC_IRQFLG           ; Acknowledge raster IRQ

        lda #$3B                 ; Bitmap mode (MSB raster = 0)
        sta VIC_CTRL1
        lda #$D8                 ; Multicolor on
        sta VIC_CTRL2
        lda #MEMPTR_BITMAP
        sta VIC_MEMPTR
        lda art_bg_col
        sta VIC_BG0

        ; Arm bottom split IRQ
        lda #<irq_split
        sta IRQ_VEC_LO
        lda #>irq_split
        sta IRQ_VEC_HI
        lda #RASTER_SPLIT
        sta VIC_RASTER

        jmp KERNAL_RTI

@not_raster_top:
        jmp KERNAL_IRQ

; ----------------------------------------------------------------------------
; Mid-screen Split IRQ (line $92 -> hblank before row 12 at $93): switch to Text
; Preloads A/X/Y so all VIC register writes complete inside the invisible
; right-border/hblank window (NTSC 65 cycles/line, zero visible scanline jitter).
; Chains into KERNAL_IRQ ($EA31) once per frame for keyboard & 60Hz jiffy clock.
; ----------------------------------------------------------------------------
irq_split:
        lda VIC_IRQFLG
        and #$01
        beq @not_raster_split

        ; Preload registers while beam finishes right edge of line $92
        nop
        lda #$1B                 ; Standard text mode (BMM=0)
        ldx #$C8                 ; Hi-Res text (MCM=0)
        ldy #MEMPTR_TEXT         ; Screen $C400, Custom Charset $C800

        ; Atomic switch in right-border / hblank before line $93 badline
        sta VIC_CTRL1
        stx VIC_CTRL2
        sty VIC_MEMPTR
        lda txt_bg_col
        sta VIC_BG0

        lda #$01
        sta VIC_IRQFLG           ; Acknowledge raster IRQ

        ; Re-arm top-of-frame IRQ
        lda #<irq_top
        sta IRQ_VEC_LO
        lda #>irq_top
        sta IRQ_VEC_HI
        lda #RASTER_TOP
        sta VIC_RASTER

        ; Let KERNAL handle keyboard scan + jiffy clock once per frame
        jmp KERNAL_IRQ

@not_raster_split:
        jmp KERNAL_IRQ

; ----------------------------------------------------------------------------
; void __fastcall__ video_restore_kernal(void)
; Cleanly restores standard C64 Bank 0 / ROM charset on exit.
; ----------------------------------------------------------------------------
_video_restore_kernal:
        jsr stop_raster_irq
        jsr _sid_silence
        lda CIA2_PRA
        ora #$03                 ; Bank 0 ($0000-$3FFF)
        sta CIA2_PRA
        lda #$1B
        sta VIC_CTRL1
        lda #$C8
        sta VIC_CTRL2
        lda #$15                 ; Default screen $0400, uppercase/graphics ROM
        sta VIC_MEMPTR
        lda #$0E
        sta VIC_BORDER
        lda #$06
        sta VIC_BG0
        rts

; ============================================================================
; Subtle 6581 SID Micro-SFX (Voice 1 & Voice 2)
; ============================================================================

_sid_init:
        ldx #$18
        lda #$00
@clr:
        sta SID_BASE,x
        dex
        bpl @clr
        lda #$0A                 ; Moderate master volume (10/15)
        sta SID_BASE+$18
        rts

_sid_silence:
        lda #$00
        sta SID_BASE+$04
        sta SID_BASE+$0B
        sta SID_BASE+$12
        sta SID_BASE+$18
        rts

; Short crisp navigation click
_sid_beep_click:
        lda #$08
        sta SID_BASE+$18
        lda #$00
        sta SID_BASE+$04         ; Gate off
        lda #$00
        sta SID_BASE+$00
        lda #$28                 ; Pitch ~1 kHz
        sta SID_BASE+$01
        lda #$02                 ; Fast attack, short decay
        sta SID_BASE+$05
        lda #$02                 ; Zero sustain, fast release
        sta SID_BASE+$06
        lda #$11                 ; Triangle + gate on
        sta SID_BASE+$04
        rts

; Pleasant 2-voice chord shimmer for Mythic / Game Changer / Party flip
_sid_beep_chime:
        lda #$0B
        sta SID_BASE+$18
        ; Voice 1: C5
        lda #$00
        sta SID_BASE+$04
        lda #$51
        sta SID_BASE+$00
        lda #$22
        sta SID_BASE+$01
        lda #$09                 ; Instant attack, medium decay
        sta SID_BASE+$05
        lda #$08                 ; Release
        sta SID_BASE+$06
        lda #$11                 ; Triangle + gate
        sta SID_BASE+$04
        ; Voice 2: G5 (perfect fifth)
        lda #$00
        sta SID_BASE+$0B
        lda #$3A
        sta SID_BASE+$07
        lda #$33
        sta SID_BASE+$08
        lda #$0A
        sta SID_BASE+$0C
        lda #$09
        sta SID_BASE+$0D
        lda #$11
        sta SID_BASE+$0B
        rts

; Low subtle error buzz
_sid_beep_error:
        lda #$0A
        sta SID_BASE+$18
        lda #$00
        sta SID_BASE+$04
        lda #$00
        sta SID_BASE+$00
        lda #$0A                 ; Low tone
        sta SID_BASE+$01
        lda #$07
        sta SID_BASE+$05
        lda #$04
        sta SID_BASE+$06
        lda #$21                 ; Sawtooth + gate
        sta SID_BASE+$04
        rts
