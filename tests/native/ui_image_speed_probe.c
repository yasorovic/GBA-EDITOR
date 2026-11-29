/* ui_image_speed_probe.c : la grammaire de `UIImageInfo.speed`, jouée par le VRAI `ui_image_update`.

   Trois images partagent un état qui BOUCLE sur 2 frames à la vitesse 8 (st_speed), toutes `playing`.
   Leur surcharge `speed` diffère : -1 (suit la vitesse de l'état), 0 (figé), 2 (explicite, plus rapide
   que l'état). On fait tourner `ui_image_update` et on imprime la frame vivante de chaque image après
   1, 2 et 40 ticks — le tick d'animation tourne avant le dessin, la VRAM factice n'est là que pour le lien.

   SORTIE : « <ticks> <image> <frame> ». */

#include <stdio.h>

static unsigned short fake_vram[0x8000];
#define MAP_RAM(sbb) ((vu16 *)(fake_vram + (sbb) * 0x400))

#define GBA_ENGINE_IMPL
#include "gba_engine.h"

vu16    gba_shim_registers[16];
OBJATTR gba_shim_oam[128];

void CpuFastSet(const void *source, void *dest, u32 mode) {
    (void)source; (void)dest; (void)mode;
}

const unsigned short g_palettes[1][16] = {{0}};
const int            g_palette_count = 0;
const unsigned int   g_save_id[1]  = {0};
const unsigned short g_save_idx[1] = {0};
const int            g_save_def[1] = {0};
const int            g_save_count = 0;
const int            g_save_slots = 0;
const int            g_save_slot_size = 0;
const FontInfo       g_fonts[1];
const int            g_font_count = 0;
const unsigned char  g_lang_font_0[1] = {0};
const unsigned char* const g_lang_font[1] = {g_lang_font_0};
int g_lang = 0;
int g_lang_reload = 0;
const int g_lang_count = 1;
const unsigned short* const g_texts_0[1] = {0};
const unsigned short* const* const g_texts[1] = {g_texts_0};
const unsigned short g_text_len_0[1] = {0};
const unsigned short* const g_text_len[1] = {g_text_len_0};
const TextEvent* const g_text_events_0[1] = {0};
const TextEvent* const* const g_text_events[1] = {g_text_events_0};
const unsigned short g_text_ev_count_0[1] = {0};
const unsigned short* const g_text_ev_count[1] = {g_text_ev_count_0};
const unsigned short g_text_values_0[1] = {0};
const unsigned short* const g_text_values[1] = {g_text_values_0};
const unsigned short g_save_len[1]  = {0};
const unsigned char  g_save_bits[1] = {0};
const UIRegionInfo   g_ui_regions[1];
const int            g_ui_region_count = 0;
const UIListInfo     g_ui_lists[1];
const short          g_ui_list_rows[1] = {0};
const int            g_ui_list_count = 0;
int g_ui_list_index[1], g_ui_list_first[1], g_ui_list_total[1], g_ui_list_timer[1];
int g_ui_list_active[1], g_ui_list_shown[1];
short g_ui_list_row_text[1] = {-1};
u32 _g_keys_held = 0;
int cam_x, cam_y;

int  global_read (int i)        { (void)i; return 0; }
void global_write(int i, int v) { (void)i; (void)v; }
int  global_read_at (int i, int k)        { (void)i; (void)k; return 0; }
void global_write_at(int i, int k, int v) { (void)i; (void)k; (void)v; }

/* Un état, direction omni, 2 frames (0 et 1), boucle, vitesse 8. */
static const unsigned char dirs0[2][3] = {{0, 0, 2}, {255, 0, 0}};
static const unsigned char st_start[1] = {0}, st_speed[1] = {8}, st_loop[1] = {1};

#define IMG(xpos, spd) { .x = (xpos), .y = 8, .w = 16, .h = 16, .target = 0, .anchor = 0, .actor = -1, \
    .dirs = dirs0, .state_start = st_start, .state_speed = st_speed, .state_loop = st_loop, \
    .n_states = 1, .state0 = 0, .playing = 1, .tile_base = 0, .tiles_per_frame = 4, \
    .oam_rel = 0, .priority = 0, .cols = 1, .rows = 1, .speed = (spd), .elem = 0 }

const UIImageInfo g_ui_images[3] = { IMG(8, -1), IMG(32, 0), IMG(56, 2) };
const int g_ui_image_count = 3;
const UIElementInfo g_ui_elements[1] = {{-1, 1}};   /* un seul élément visible, partagé */
const int g_ui_element_count = 1;

static void run(int n) { for (int t = 0; t < n; t++) ui_image_update(); }

int main(void) {
    g_text_layer = 0;
    g_bgcnt_sh[0] = (unsigned short)(4 << 8);
    ui_elements_reset();
    ui_images_reset();
    for (int i = 0; i < 3; i++) ui_image_set_bg_base(i, 100 + i * 8);

    run(1);
    for (int i = 0; i < 3; i++) printf("1 %d %d\n", i, g_ui_img[i].frame);
    run(1);                                   /* total : 2 ticks */
    for (int i = 0; i < 3; i++) printf("2 %d %d\n", i, g_ui_img[i].frame);
    run(38);                                  /* total : 40 ticks */
    for (int i = 0; i < 3; i++) printf("40 %d %d\n", i, g_ui_img[i].frame);
    return 0;
}
