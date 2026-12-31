using UnrealBuildTool;

public class BlendkitViewport : ModuleRules
{
	public BlendkitViewport(ReadOnlyTargetRules Target) : base(Target)
	{
		PCHUsage = PCHUsageMode.UseExplicitOrSharedPCHs;

		PublicDependencyModuleNames.AddRange(new string[]
		{
			"Core",
			"CoreUObject",
			"Engine",
		});

		// Editor-only: UnrealEd/LevelEditor expose GEditor, FEditorViewportClient
		// and the active level viewport - none of this exists in cooked builds.
		// The module Type is "Editor" in Blendkit.uplugin so it is only ever
		// compiled/loaded for editor targets.
		PrivateDependencyModuleNames.AddRange(new string[]
		{
			"UnrealEd",
			"LevelEditor",
			"Slate",
			"SlateCore",
			"InputCore",          // key/mouse enums for drag detection
			"ApplicationCore",    // clipboard support
			"ImageWrapper",       // decode downloaded thumbnails into Slate brushes
			"ImageCore",
			"AssetRegistry",
			"WorkspaceMenuStructure", // dockable tab menu group
			"DesktopPlatform",
			"RenderCore",         // scene proxy of the preview mesh
			"RHI",
			"Projects",           // IPluginManager: locate the logo in the plugin
		});
	}
}
