// Python <-> Slate bridge for the native Blendkit editor UI.
//
// The Slate UI (SBlendkitAssetBar) is pure presentation; all data and actions
// still flow through the existing engine-agnostic Python core (client_lib,
// search, placement, bookmarks). This UObject is the bridge:
//
//   * Slate -> Python : dynamic multicast delegates the Python glue binds to
//     (search requested, drag started, bookmark toggled, ...). Slate broadcasts
//     them; Python reacts using the engine-agnostic core.
//   * Python -> Slate : BlueprintCallable UFUNCTIONs Python calls to push
//     results / thumbnails / status. These fire native (C++) multicast
//     delegates the Slate widget listens to.
//
// Everything here must be touched on the game thread only (Slate + UObject);
// the Python glue marshals background client callbacks onto the Slate tick
// before calling in.
#pragma once

#include "CoreMinimal.h"
#include "UObject/Object.h"
#include "BlendkitBridge.generated.h"

USTRUCT(BlueprintType)
struct FBlendkitAssetItem
{
	GENERATED_BODY()

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString AssetId;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString Name;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString AssetType;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	bool bCanDownload = true;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	bool bBookmarked = false;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString ThumbnailPath;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString Description;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString AuthorName;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString AuthorId;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString License;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString Price;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString Rating;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString DownloadCount;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString Tags;

	/** Number of assets in a collection (collection tiles only). */
	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	int32 ItemCount = 0;
};

/** One of the user's collections in the "Add to collection" checklist. */
USTRUCT(BlueprintType)
struct FBlendkitCollectionEntry
{
	GENERATED_BODY()

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString CollectionId;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString Title;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	int32 ItemCount = 0;

	/** Whether the asset the checklist is for is in the collection. */
	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	bool bContains = false;
};

USTRUCT(BlueprintType)
struct FBlendkitSettings
{
	GENERATED_BODY()

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString GlobalDir;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString BlenderExecutable;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString Resolution = TEXT("ORIGINAL");

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	bool bVerifySsl = true;

	/** SYSTEM, ENVIRONMENT, NONE or CUSTOM (matches the client's --proxy_which). */
	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString ProxyWhich = TEXT("SYSTEM");

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString ProxyAddress;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString TrustedCaCerts;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	bool bSendUsageData = true;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	bool bShowOnStart = false;

	/** Asset bar thumbnail size in pixels (48-256), as in the Maya and Houdini add-ons. */
	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	int32 ThumbnailSize = 128;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	bool bLoggedIn = false;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	bool bLoginPending = false;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	bool bBlenderPending = false;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString AccountStatus;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString BlenderStatus;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString Message;
};

/** Search filters edited in the asset bar's Filters panel (same set as the Maya plugin). */
USTRUCT(BlueprintType)
struct FBlendkitSearchFilters
{
	GENERATED_BODY()

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	bool bFreeOnly = false;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	bool bMyAssetsOnly = false;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	bool bBookmarkedOnly = false;

	/** Minimum quality rating, 0 = off. */
	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	int32 QualityLimit = 0;

	/** ANY, FREE, ROYALTY_FREE, FULL or USAGE_RIGHTS. */
	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString License = TEXT("ANY");

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	bool bAnimatedOnly = false;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	bool bTextureResolution = false;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	int32 TextureResolutionMin = 256;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	int32 TextureResolutionMax = 4096;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	bool bPolyCount = false;

	/** Face counts in thousands, as in the Maya panel. */
	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	int32 PolyCountMinK = 0;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	int32 PolyCountMaxK = 0;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	bool bFileSize = false;

	/** Megabytes. */
	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	int32 FileSizeMin = 0;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	int32 FileSizeMax = 500;

	/** ANY, REALISTIC, PAINTERLY, LOWPOLY, ANIME, 2D_VECTOR, 3D_GRAPHICS or OTHER. */
	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString Style = TEXT("ANY");

	/** UNSPECIFIED, NEW, USED, OLD or DESOLATE. */
	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString Condition = TEXT("UNSPECIFIED");

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	bool bDesignYear = false;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	int32 DesignYearMin = 1950;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	int32 DesignYearMax = 2030;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	bool bGeometryNodes = false;
};

USTRUCT(BlueprintType)
struct FBlendkitReportInfo
{
	GENERATED_BODY()

	/** Markdown list of versions/OS shown in the window and copied to the clipboard. */
	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString EnvironmentText;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString BugReportUrl;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString FeatureRequestUrl;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString IssuesUrl;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString UnrealLogDir;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString ClientLogDir;
};

// Slate -> Python.
DECLARE_DYNAMIC_MULTICAST_DELEGATE_TwoParams(FBlendkitSearchRequested, const FString&, Query, const FString&, AssetType);
DECLARE_DYNAMIC_MULTICAST_DELEGATE_OneParam(FBlendkitAssetAction, const FString&, AssetId);
DECLARE_DYNAMIC_MULTICAST_DELEGATE_ThreeParams(FBlendkitMembershipAction, const FString&, AssetId, const FString&, CollectionId, bool, bWanted);
DECLARE_DYNAMIC_MULTICAST_DELEGATE_TwoParams(FBlendkitCreateCollectionAction, const FString&, AssetId, const FString&, Title);
DECLARE_DYNAMIC_MULTICAST_DELEGATE(FBlendkitSimpleAction);
DECLARE_DYNAMIC_MULTICAST_DELEGATE_OneParam(FBlendkitSettingsAction, const FBlendkitSettings&, Settings);
DECLARE_DYNAMIC_MULTICAST_DELEGATE_OneParam(FBlendkitTextAction, const FString&, Text);

// Python -> Slate (native, not reflected).
DECLARE_MULTICAST_DELEGATE(FBlendkitResultsChanged);
DECLARE_MULTICAST_DELEGATE_TwoParams(FBlendkitThumbnailChanged, const FString& /*AssetId*/, const FString& /*Path*/);
DECLARE_MULTICAST_DELEGATE_OneParam(FBlendkitStatusChanged, const FString& /*Text*/);
DECLARE_MULTICAST_DELEGATE(FBlendkitCollectionChanged);
DECLARE_MULTICAST_DELEGATE(FBlendkitSettingsChanged);
DECLARE_MULTICAST_DELEGATE_ThreeParams(FBlendkitCollectionsChanged, const FString& /*AssetId*/, const TArray<FBlendkitCollectionEntry>& /*Entries*/, const FString& /*Message*/);

UCLASS(BlueprintType)
class UBlendkitBridge : public UObject
{
	GENERATED_BODY()

public:
	/** Process-wide singleton (root-kept). */
	UFUNCTION(BlueprintCallable, Category = "Blendkit")
	static UBlendkitBridge* Get();

	/** Open (or focus) the native asset-bar dockable tab. */
	UFUNCTION(BlueprintCallable, Category = "Blendkit")
	void OpenTab();

	UFUNCTION(BlueprintCallable, Category = "Blendkit")
	void OpenSettingsTab();

	UFUNCTION(BlueprintCallable, Category = "Blendkit")
	void SetSettings(const FBlendkitSettings& InSettings);

	/** Open (or focus) the bug report / feature request window with fresh environment info. */
	UFUNCTION(BlueprintCallable, Category = "Blendkit")
	void OpenReportWindow(const FBlendkitReportInfo& InInfo);

	/** Replace the current result set (called from Python after a search). */
	UFUNCTION(BlueprintCallable, Category = "Blendkit")
	void SetResults(const TArray<FBlendkitAssetItem>& InItems);

	/** Update one tile's thumbnail once the client has downloaded it. */
	UFUNCTION(BlueprintCallable, Category = "Blendkit")
	void SetThumbnail(const FString& AssetId, const FString& Path);

	/** Set the status-line text (e.g. "Searching…", "42 results"). */
	UFUNCTION(BlueprintCallable, Category = "Blendkit")
	void SetStatus(const FString& Text);

	/** Show the user's collections in the checklist of an asset, with a message under them. */
	UFUNCTION(BlueprintCallable, Category = "Blendkit")
	void SetCollections(const FString& AssetId, const TArray<FBlendkitCollectionEntry>& InEntries, const FString& Message);

	// Slate -> Python (Python binds via add_callable).
	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString SearchOrder;

	/** Filters panel state; Slate writes it before broadcasting OnSearchRequested, Python seeds it from prefs. */
	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FBlendkitSearchFilters SearchFilters;

	UPROPERTY(BlueprintAssignable, Category = "Blendkit")
	FBlendkitSearchRequested OnSearchRequested;

	UPROPERTY(BlueprintAssignable, Category = "Blendkit")
	FBlendkitAssetAction OnAssetDragStarted;

	UPROPERTY(BlueprintAssignable, Category = "Blendkit")
	FBlendkitAssetAction OnAssetActivated;

	/** A plain click on an asset tile (no drag): place it at the world origin. */
	UPROPERTY(BlueprintAssignable, Category = "Blendkit")
	FBlendkitAssetAction OnAssetClicked;

	UPROPERTY(BlueprintAssignable, Category = "Blendkit")
	FBlendkitAssetAction OnBookmarkToggled;

	/** The checklist of an asset opened: load the user's collections. */
	UPROPERTY(BlueprintAssignable, Category = "Blendkit")
	FBlendkitAssetAction OnCollectionsRequested;

	/** A collection was ticked (add the asset) or unticked (remove it). */
	UPROPERTY(BlueprintAssignable, Category = "Blendkit")
	FBlendkitMembershipAction OnCollectionToggled;

	UPROPERTY(BlueprintAssignable, Category = "Blendkit")
	FBlendkitCreateCollectionAction OnCollectionCreateRequested;

	// Fired when the grid is scrolled near the end (request the next page).
	UPROPERTY(BlueprintAssignable, Category = "Blendkit")
	FBlendkitSimpleAction OnLoadMoreRequested;

	UPROPERTY(BlueprintAssignable, Category = "Blendkit")
	FBlendkitSimpleAction OnSettingsRequested;

	UPROPERTY(BlueprintAssignable, Category = "Blendkit")
	FBlendkitSettingsAction OnSettingsSaved;

	UPROPERTY(BlueprintAssignable, Category = "Blendkit")
	FBlendkitSimpleAction OnLoginRequested;

	UPROPERTY(BlueprintAssignable, Category = "Blendkit")
	FBlendkitSimpleAction OnLogoutRequested;

	UPROPERTY(BlueprintAssignable, Category = "Blendkit")
	FBlendkitTextAction OnManualKeyRequested;

	UPROPERTY(BlueprintAssignable, Category = "Blendkit")
	FBlendkitTextAction OnBlenderDetectRequested;

	/** Collection the Collections tab shows the assets of; empty lists collections. Slate sets it. */
	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString OpenCollectionId;

	UPROPERTY(BlueprintReadWrite, Category = "Blendkit")
	FString OpenCollectionName;

	/** Open a collection's assets, or go back to the list with an empty id; the asset bar searches again. */
	void SetOpenCollection(const FString& Id, const FString& Name)
	{
		OpenCollectionId = Id;
		OpenCollectionName = Name;
		OnCollectionChanged.Broadcast();
	}

	// Slate -> Slate: a tile opened a collection, the asset bar resets its search.
	FBlendkitCollectionChanged OnCollectionChanged;

	// Python -> Slate (Slate binds in C++).
	FBlendkitResultsChanged OnResultsChanged;
	FBlendkitThumbnailChanged OnThumbnailChanged;
	FBlendkitStatusChanged OnStatusChanged;
	FBlendkitSettingsChanged OnSettingsChanged;
	FBlendkitCollectionsChanged OnCollectionsChanged;

	const TArray<FBlendkitAssetItem>& GetResults() const { return Results; }
	const FString& GetStatus() const { return Status; }
	const FBlendkitSettings& GetSettings() const { return Settings; }
	const FBlendkitReportInfo& GetReportInfo() const { return ReportInfo; }

	static void AddReferencedObjects(UObject* InThis, FReferenceCollector& Collector);

private:
	UPROPERTY()
	FBlendkitSettings Settings;

	UPROPERTY()
	FBlendkitReportInfo ReportInfo;

	UPROPERTY()
	TArray<FBlendkitAssetItem> Results;

	UPROPERTY(Transient)
	TArray<TObjectPtr<UObject>> BoundCallables;

	FString Status;
};
