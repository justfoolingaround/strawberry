//! End-to-end tests against the installed libass.
use straw_draw::{
    Canvas, Event, Font, Matrix, Picture, Plane, Planes, Range, Rect, Renderer, Script, available, default_header,
};
const CANVAS: Canvas =
    Canvas { width: 640, height: 360, active: Rect { x: 0, y: 0, width: 640, height: 360 }, sample_aspect: 1. };
fn script(text: &str) -> Script {
    Script::events(
        &default_header(640, 360),
        vec![Event { start_ms: 0, duration_ms: 3000, chunk: format!("0,0,Default,,0,0,0,,{text}").into_bytes() }],
    )
    .unwrap()
}
fn renderer(text: &str) -> Renderer {
    Renderer::new(&script(text), CANVAS).unwrap()
}
fn pixels(r: &mut Renderer, time: i64) -> Vec<u8> {
    let mut data = vec![128; 640 * 540];
    let (y, uv) = data.split_at_mut(640 * 360);
    r.render(time).blend(&mut Picture {
        width: 640,
        height: 360,
        planes: Planes::Nv12 { y: Plane { data: y, stride: 640 }, uv: Plane { data: uv, stride: 640 } },
        matrix: Matrix::Bt709,
        range: Range::Limited,
    });
    data
}
#[test]
fn layout() {
    fn send<T: Send>() {}
    send::<Renderer>();
    available().unwrap();
    let mut r = renderer(r"{\an8}Heading");
    let bounds = r.render(100).bounds().unwrap();
    assert!(bounds.y + (bounds.height as i32) < 120);
    assert!(!r.render(101).changed());
    assert!(r.render(3000).changed());
    assert!(r.render(3001).is_empty());
    assert!(pixels(&mut r, 3002).iter().all(|&p| p == 128));
    let mut r = renderer(r"{\an5\pos(150,120)}Center");
    let rect = r.render(0).bounds().unwrap();
    assert!((rect.x + rect.width as i32 / 2 - 150).abs() < 12);
    assert!((rect.y + rect.height as i32 / 2 - 120).abs() < 12);
}
#[test]
fn red_and_bounds() {
    let mut r = renderer(r"{\fs80\c&H0000FF&\bord0\shad0}MMMM");
    let rect = r.render(100).bounds().unwrap();
    let data = pixels(&mut r, 100);
    let (y, uv) = data.split_at(640 * 360);
    assert!(y.contains(&63));
    assert!(uv.as_chunks::<2>().0.contains(&[102, 240]));
    for (i, &p) in data.iter().enumerate() {
        let x = (i % 640) as i32;
        let row = (i / 640) as i32;
        let y = if row < 360 { row } else { (row - 360) * 2 };
        if x < rect.x || y < rect.y || x >= rect.x + rect.width as i32 || y >= rect.y + rect.height as i32 {
            assert_eq!(p, 128);
        }
    }
}
#[test]
fn karaoke() {
    let mut r = renderer(r"{\kf200}Karaoke");
    assert_ne!(pixels(&mut r, 200), pixels(&mut r, 1500));
}
#[test]
fn scripts() {
    for (lang, text) in [("ja", "日本語"), ("ar", "العربية")] {
        if !std::process::Command::new("fc-list")
            .arg(format!(":lang={lang}"))
            .output()
            .is_ok_and(|o| !o.stdout.is_empty())
        {
            eprintln!("No font for {lang}, skipping");
            continue;
        }
        let data = format!("{}Dialogue: 0,0:00:00.00,0:00:02.00,Default,,0,0,0,,{text}\n", default_header(640, 360));
        let mut r = Renderer::new(&Script::ass(data.as_bytes()).unwrap(), CANVAS).unwrap();
        assert!(!r.render(500).is_empty());
    }
}
#[test]
fn attachment() {
    let Ok(mut data) = std::fs::read("/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf") else {
        eprintln!("No DejaVu Serif fixture");
        return;
    };
    for (src, dst) in [("DejaVu Serif", "DrawQA Serif"), ("DejaVuSerif", "DrawQASerif")] {
        for wide in [false, true] {
            let encode = |s: &str| {
                if wide {
                    s.encode_utf16().flat_map(u16::to_be_bytes).collect::<Vec<_>>()
                } else {
                    s.as_bytes().to_vec()
                }
            };
            let old = encode(src);
            let new = encode(dst);
            while let Some(i) = data.windows(old.len()).position(|s| s == old) {
                data[i..i + old.len()].copy_from_slice(&new);
            }
        }
    }
    let s = script(r"{\fnDrawQA Serif\b0}Serif Test");
    let fallback = pixels(&mut Renderer::new(&s, CANVAS).unwrap(), 0);
    let attached = s.with_fonts(vec![Font { name: "draw.ttf".into(), data }]).unwrap();
    let actual = pixels(&mut Renderer::new(&attached, CANVAS).unwrap(), 0);
    assert_ne!(actual, fallback);
    assert_eq!(actual, pixels(&mut renderer(r"{\fnDejaVu Serif\b0}Serif Test"), 0));
}
#[test]
fn timedtext() {
    let s = Script::srv3(
        br##"<timedtext format="3">
        <head><wp id="1" ap="0" ah="0" av="0"/><pen id="2" fc="#FF0000" sz="300"/></head>
        <body><p t="500" d="1200" wp="1" p="2">MMMM{\pos(500,500)}<s t="600"> more</s></p></body>
        </timedtext>"##,
    )
    .unwrap();
    let mut r = Renderer::new(&s, CANVAS).unwrap();
    assert!(r.render(499).is_empty());
    let first = r.render(500).bounds().unwrap();
    assert!(first.x < 30 && first.y < 30);
    assert!(pixels(&mut r, 500)[640 * 360..].as_chunks::<2>().0.contains(&[102, 240]));
    assert!(r.render(1100).bounds().unwrap().width > first.width);
    assert!(r.render(1700).is_empty());
}
#[test]
fn bars() {
    let canvas = Canvas { active: Rect { x: 0, y: 60, width: 640, height: 240 }, ..CANVAS };
    let script = script("caption");
    let normal = Renderer::new(&script, canvas).unwrap().render(100).bounds().unwrap();
    let plain = Renderer::new(&script.restyle(640, 240).unwrap(), canvas).unwrap().render(100).bounds().unwrap();
    assert!(normal.y < 300 && plain.y >= 300, "{normal:?} {plain:?}");
}

#[test]
fn opaque_box() {
    let script = Script::srv3(br##"<pen id="2" bc="#FF0000" bo="255" /><p d="1000" p="2">I          I</p>"##).unwrap();
    let mut r = Renderer::new(&script, CANVAS).unwrap();
    let data = pixels(&mut r, 0);
    assert!((300..360).any(|i| data[i * 640 + 320] == 63));
}
