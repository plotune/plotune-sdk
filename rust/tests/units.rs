use plotune_sdk::crypto::{is_nonce, is_token, new_nonce, new_token, proof, proof_matches};
use plotune_sdk::protocol::{decode, encode_sink, Block};
use plotune_sdk::{indicator, pie, FormLayout, SignalDefinition, SignalOptions};

#[test]
fn tokens_and_proofs() {
    assert!(is_token(&new_token()));
    assert!(is_nonce(&new_nonce()));
    assert!(!is_token("short"));
    let token = new_token();
    let app = proof(&token, "app", "AAAAAAAAAAAAAAAAAAAAAA", "BBBBBBBBBBBBBBBBBBBBBB");
    let extension = proof(&token, "extension", "AAAAAAAAAAAAAAAAAAAAAA", "BBBBBBBBBBBBBBBBBBBBBB");
    assert_ne!(app, extension);
    assert!(proof_matches(&app, &app));
    assert!(!proof_matches(&app, &extension));
}

#[test]
fn a_sink_frame_decodes_to_what_was_encoded() {
    let blocks =
        [Block { id: 2, times: vec![0.5, 1.5], values: vec![10.0, 11.0] }, Block { id: 3, times: vec![0.5, 1.5], values: vec![1.0, 0.0] }];
    let frame = decode(&encode_sink(7, 3, 1, &blocks)).unwrap();
    assert_eq!((frame.sink, frame.seq, frame.dropped), (7, 3, 1));
    assert_eq!(frame.blocks, blocks);
    assert!(decode(&[1, 0, 0]).is_err());
}

#[test]
fn signal_definitions_are_checked() {
    assert_eq!(SignalDefinition::new("a/b", SignalOptions::default().group("x/y")).unwrap().group, ["x", "y"]);
    assert!(SignalDefinition::new("", SignalOptions::default()).is_err());
    let message = SignalDefinition::new("g", SignalOptions::default().labels([(0, "Off")])).unwrap().message(4);
    assert_eq!(message["values"]["0"], "Off");
}

#[test]
fn forms_and_panel_values() {
    let schema = FormLayout::new().tab("T").switch("on", "On").slider("level", "Level").max(10.0).to_schema();
    assert_eq!(schema["fields"]["level"]["max"], 10.0);
    assert_eq!(indicator("good", "Run")["tone"], "good");
    assert_eq!(pie([("A", 1.0)])[0]["label"], "A");
}

#[test]
#[should_panic(expected = "already defined")]
fn a_field_key_is_used_once() {
    let _ = FormLayout::new().tab("T").text("a", "A").text("a", "Again");
}
