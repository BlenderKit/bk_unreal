// Native (Slate) Blendkit asset bar — a dockable editor panel prototype that
// mirrors the Qt asset bar (ui/asset_bar.py) but lives inside Unreal's own UI,
// so it shares the editor thread, event loop and input system (no Qt threading
// marshaling, no macOS scroll/event-leak hacks). Data + actions flow through
// UBlendkitBridge to the existing Python core.
#pragma once

#include "CoreMinimal.h"
#include "Widgets/SCompoundWidget.h"
#include "Widgets/Views/STileView.h"

class SSearchBox;
class SEditableTextBox;
class STextBlock;
struct FBlendkitAssetItem;

/** One tile's view-model: a copy of the bridge item plus its loaded brush. */
struct FBlendkitTileItem
{
	FString AssetId;
	FString Name;
	FString AssetType;
	bool bCanDownload = true;
	bool bBookmarked = false;
	FString ThumbnailPath;
	TSharedPtr<FSlateBrush> Brush;

	FString Description;
	FString AuthorName;
	FString AuthorId;
	FString License;
	FString Price;
	FString Rating;
	FString DownloadCount;
	FString Tags;
	int32 ItemCount = 0;
};

class SBlendkitAssetBar : public SCompoundWidget
{
public:
	SLATE_BEGIN_ARGS(SBlendkitAssetBar) {}
	SLATE_END_ARGS()

	void Construct(const FArguments& InArgs);
	virtual ~SBlendkitAssetBar() override;

	virtual void Tick(const FGeometry& AllottedGeometry, const double InCurrentTime, const float InDeltaTime) override;

private:
	void RebuildItems();
	void OnSettingsChanged();
	void OnThumbnailChanged(const FString& AssetId, const FString& Path);
	void OnStatusChanged(const FString& Text);
	void OnCollectionChanged();

	TSharedRef<class ITableRow> OnGenerateTile(TSharedPtr<FBlendkitTileItem> Item, const TSharedRef<STableViewBase>& Owner);
	void OnSearchCommitted(const FText& Text, ETextCommit::Type CommitType);
	void TriggerSearch();
	void OnListScrolled(double ScrollOffset);
	void OpenSettings();

	/** Blendkit logo for the header, loaded from the plugin's icons. */
	TSharedPtr<FSlateBrush> LogoBrush;

	TArray<TSharedPtr<FString>> AssetTypes;
	TSharedPtr<FString> CurrentType;
	using FSearchOrder = TPair<FString, FText>;
	TArray<TSharedPtr<FSearchOrder>> SearchOrders;
	TSharedPtr<FSearchOrder> CurrentOrder;

	// Filters panel (state lives in UBlendkitBridge::SearchFilters).
	TSharedRef<SWidget> MakeFiltersPanel();
	TSharedRef<SWidget> MakeFilterCheck(const FText& Label, bool* Value, const FText& Tip = FText::GetEmpty());
	TSharedRef<SWidget> MakeFilterRange(bool* Enabled, int32* Min, int32* Max, int32 Lo, int32 Hi, int32 Step, const FText& Suffix);
	TSharedRef<SWidget> MakeFilterCombo(const FText& Label, TArray<TSharedPtr<FSearchOrder>>* Options, FString* Value);
	FText GetFiltersHeader() const;
	TArray<TSharedPtr<FSearchOrder>> LicenseOptions;
	TArray<TSharedPtr<FSearchOrder>> StyleOptions;
	TArray<TSharedPtr<FSearchOrder>> ConditionOptions;

	TArray<TSharedPtr<FBlendkitTileItem>> Items;
	TSharedPtr<STileView<TSharedPtr<FBlendkitTileItem>>> TileView;
	TSharedPtr<SSearchBox> SearchBox;
	TSharedPtr<STextBlock> StatusText;

	FDelegateHandle ResultsHandle;
	FDelegateHandle ThumbHandle;
	FDelegateHandle StatusHandle;
	FDelegateHandle CollectionHandle;
	FDelegateHandle SettingsHandle;

	// Thumbnail size from the settings; tiles are sized from it.
	int32 ThumbnailSize = 128;

	// Last DPI/layout scale seen; a change (e.g. maximize/restore) forces the
	// tile grid to re-measure so text/thumbnails don't render at a stale scale.
	float LastLayoutScale = -1.f;
};
