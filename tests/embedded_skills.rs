use agent_skills::{DD_APM_SUB_SKILLS, DD_LLMO_SUB_SKILLS};

fn frontmatter_name(body: &str) -> &str {
    body.lines()
        .find_map(|line| line.strip_prefix("name:"))
        .map(str::trim)
        .unwrap_or("")
}

fn body<'a>(skills: &'a [(&str, &str)], key: &str) -> &'a str {
    skills
        .iter()
        .find(|(candidate, _)| *candidate == key)
        .unwrap_or_else(|| panic!("missing embedded skill {key}"))
        .1
}

#[test]
fn similar_observability_skills_keep_their_own_names() {
    let names = [
        "agent-observability-eval-bootstrap",
        "agent-observability-eval-pipeline",
        "agent-observability-experiment-analyzer",
        "agent-observability-experiment-bootstrap",
        "agent-observability-session-classify",
        "agent-observability-trace-rca",
        "agent-observability-replay-trace",
    ];

    for name in names {
        let skill = body(DD_LLMO_SUB_SKILLS, &format!("{name}/SKILL.md"));
        assert_eq!(frontmatter_name(skill), name);
    }
}

#[test]
fn reported_observability_descriptions_fit_copilot_limit() {
    let skills = [
        include_str!("../agent-observability/agent-observability-build-eval-from-annotations/SKILL.md"),
        include_str!("../agent-observability/agent-observability-eval-pipeline/SKILL.md"),
        include_str!("../agent-observability/agent-observability-replay-trace/SKILL.md"),
    ];

    for skill in skills {
        let frontmatter = skill.split("---").nth(1).expect("missing frontmatter");
        let mut lines = frontmatter.lines();
        let description = lines
            .find_map(|line| line.strip_prefix("description: "))
            .expect("missing description");
        let description = if description == ">-" {
            lines
                .take_while(|line| line.starts_with("  "))
                .map(str::trim)
                .collect::<Vec<_>>()
                .join(" ")
        } else {
            assert!(
                !description.starts_with(['>', '|']),
                "unsupported description format"
            );
            description.to_owned()
        };
        let length = description.encode_utf16().count();
        assert!(
            !description.is_empty() && length <= 1024,
            "{} description has {} characters",
            frontmatter_name(skill),
            length
        );
    }
}

#[test]
fn kubernetes_and_linux_copies_stay_distinct() {
    let pairs = [
        (
            "agent-install/SKILL.md",
            "Install the Datadog Agent on Kubernetes",
            "Install Datadog Agent on Linux",
        ),
        (
            "enable-ssi/SKILL.md",
            "Enable APM on Kubernetes",
            "Configure SSI and Unified Service Tags on Linux",
        ),
        (
            "verify-ssi/SKILL.md",
            "Verify APM SSI on Kubernetes",
            "Verify APM SSI on Linux",
        ),
        (
            "troubleshoot-ssi/SKILL.md",
            "Troubleshoot APM SSI on Kubernetes",
            "Troubleshoot APM SSI on Linux",
        ),
        (
            "onboarding-summary/SKILL.md",
            "tags: datadog,apm,kubernetes,ssi,summary,verification",
            "APM Onboarding Summary — Linux Host",
        ),
    ];

    for (leaf, kubernetes_marker, linux_marker) in pairs {
        let kubernetes = body(DD_APM_SUB_SKILLS, &format!("k8s-ssi/{leaf}"));
        let linux = body(DD_APM_SUB_SKILLS, &format!("linux-ssi/{leaf}"));
        assert_eq!(frontmatter_name(kubernetes), frontmatter_name(linux));
        assert_ne!(kubernetes, linux);
        assert!(
            kubernetes.contains(kubernetes_marker),
            "k8s-ssi/{leaf} lost its Kubernetes marker"
        );
        assert!(
            linux.contains(linux_marker),
            "linux-ssi/{leaf} lost its Linux marker"
        );
        assert!(
            !kubernetes.contains(linux_marker),
            "k8s-ssi/{leaf} contains the Linux copy"
        );
        assert!(
            !linux.contains(kubernetes_marker),
            "linux-ssi/{leaf} contains the Kubernetes copy"
        );
    }
}

#[test]
fn vendored_shared_files_match_their_source() {
    let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR"));
    let output = std::process::Command::new("python3")
        .arg(root.join("_shared/sync.py"))
        .arg("--check")
        .arg("--root")
        .arg(root)
        .output()
        .expect("running _shared/sync.py --check");

    assert!(
        output.status.success(),
        "a vendored copy differs from its _shared/ source; \
         run `python3 _shared/sync.py`\n{}{}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr),
    );
}
